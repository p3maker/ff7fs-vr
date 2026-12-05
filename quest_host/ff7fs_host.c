// FF7FS Quest host: runs inside the game process, from GameActivity.onCreate, before UE4 starts.
//
//  1. Installs the mod paks, Engine.ini and settings shipped in assets/ff7fs/mods.tar into the
//     app's files/ dir, when the APK carries a new version of them (assets/ff7fs/mods.id).
//  2. Points the game at the server: files/ff7fs_server_url.txt and mp_client.json (read by the
//     Lua mod). files/ff7fs/server_url_override.txt, written by tools/quest_session.py serve,
//     selects a server on the PC instead and skips step 3.
//  3. In a background thread: extracts assets/ff7fs/python.tar (CPython + server) when it
//     changed, then runs server/ff7fs_server.py on 127.0.0.1 with the embedded CPython. The
//     server lives in the game process, so it starts and ends with the game and no port is
//     opened to the network.
//
// Every failure is logged (tag FF7FS_HOST) and never stops the game.

#include <android/asset_manager.h>
#include <android/asset_manager_jni.h>
#include <android/log.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <jni.h>
#include <limits.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define PY_SSIZE_T_CLEAN
#include <Python.h>  // types only: the functions are resolved with dlsym from libpython3.14.so

#define TAG "FF7FS_HOST"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN, TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, TAG, __VA_ARGS__)

#ifndef SERVER_PORT
#define SERVER_PORT "18080"  // same port as the server on the PC
#endif
#define LOCAL_URL "http://127.0.0.1:" SERVER_PORT

static char g_files[PATH_MAX];
static AAssetManager *g_assets;
static jobject g_assets_ref;  // keeps the Java AssetManager (and so g_assets) alive
static int g_started;

// ---------------------------------------------------------------------------- files

static int mkdirs(const char *path) {
    char tmp[PATH_MAX];
    snprintf(tmp, sizeof tmp, "%s", path);
    for (char *p = tmp + 1; *p; p++) {
        if (*p == '/') {
            *p = '\0';
            if (mkdir(tmp, 0700) != 0 && errno != EEXIST) return -1;
            *p = '/';
        }
    }
    return (mkdir(tmp, 0700) != 0 && errno != EEXIST) ? -1 : 0;
}

static int mkparents(const char *path) {
    char tmp[PATH_MAX];
    snprintf(tmp, sizeof tmp, "%s", path);
    char *slash = strrchr(tmp, '/');
    if (!slash || slash == tmp) return 0;
    *slash = '\0';
    return mkdirs(tmp);
}

static int unlink_cb(const char *path, const struct stat *sb, int flag, struct FTW *ftw) {
    (void)sb; (void)flag; (void)ftw;
    return remove(path);
}

static void remove_tree(const char *path) {
    if (access(path, F_OK) == 0 && nftw(path, unlink_cb, 16, FTW_DEPTH | FTW_PHYS) != 0)
        LOGW("could not remove %s: %s", path, strerror(errno));
}

static int write_file(const char *path, const void *data, size_t len) {
    if (mkparents(path) != 0) return -1;
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    if (fd < 0) return -1;
    const char *p = data;
    while (len > 0) {
        ssize_t n = write(fd, p, len);
        if (n <= 0) { close(fd); return -1; }
        p += n;
        len -= (size_t)n;
    }
    return close(fd);
}

// Reads a small text file into buf (trailing whitespace stripped). Returns 0 on success.
static int read_text(const char *path, char *buf, size_t size) {
    FILE *f = fopen(path, "re");
    if (!f) return -1;
    size_t n = fread(buf, 1, size - 1, f);
    fclose(f);
    buf[n] = '\0';
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) buf[--n] = '\0';
    return 0;
}

static int read_asset_text(const char *name, char *buf, size_t size) {
    AAsset *a = AAssetManager_open(g_assets, name, AASSET_MODE_BUFFER);
    if (!a) return -1;
    int n = AAsset_read(a, buf, size - 1);
    AAsset_close(a);
    if (n < 0) return -1;
    buf[n] = '\0';
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) buf[--n] = '\0';
    return 0;
}

// ---------------------------------------------------------------------------- tar

static int read_full(AAsset *a, void *buf, size_t len) {
    char *p = buf;
    while (len > 0) {
        int n = AAsset_read(a, p, len);
        if (n <= 0) return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

static unsigned long long octal(const char *field, size_t len) {
    unsigned long long v = 0;
    for (size_t i = 0; i < len && field[i]; i++) {
        if (field[i] >= '0' && field[i] <= '7') v = v * 8 + (unsigned)(field[i] - '0');
    }
    return v;
}

// Extracts a ustar archive from the APK assets into dest. Returns the number of files, or -1.
static int extract_tar(const char *asset, const char *dest) {
    AAsset *a = AAssetManager_open(g_assets, asset, AASSET_MODE_STREAMING);
    if (!a) { LOGE("asset %s missing", asset); return -1; }
    static char buf[1 << 16];
    char hdr[512], name[256], path[PATH_MAX];
    int files = 0;
    for (;;) {
        if (read_full(a, hdr, sizeof hdr) != 0) { files = -1; break; }
        if (hdr[0] == '\0') break;  // end-of-archive block
        unsigned long long size = octal(hdr + 124, 12);
        char type = hdr[156];
        if (hdr[345]) snprintf(name, sizeof name, "%.155s/%.100s", hdr + 345, hdr);
        else snprintf(name, sizeof name, "%.100s", hdr);
        if (name[0] == '/' || strstr(name, "..")) { LOGE("unsafe tar member %s", name); files = -1; break; }
        snprintf(path, sizeof path, "%s/%s", dest, name);
        int fd = -1;
        if (type == '5') {
            mkdirs(path);
        } else if (type == '0' || type == '\0') {
            if (mkparents(path) != 0 || (fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600)) < 0) {
                LOGE("cannot write %s: %s", path, strerror(errno));
                files = -1;
                break;
            }
            files++;
        }
        unsigned long long left = (size + 511) & ~511ULL;  // data is padded to 512 bytes
        while (left > 0) {
            size_t chunk = left < sizeof buf ? (size_t)left : sizeof buf;
            if (read_full(a, buf, chunk) != 0) { files = -1; break; }
            if (fd >= 0) {
                size_t data = size < chunk ? (size_t)size : chunk;
                if (data > 0 && write(fd, buf, data) != (ssize_t)data) { files = -1; break; }
                size -= data;
            }
            left -= chunk;
        }
        if (fd >= 0) close(fd);
        if (files < 0) break;
    }
    AAsset_close(a);
    return files;
}

// Installs assets/ff7fs/<kind>.tar when assets/ff7fs/<kind>.id differs from the installed id.
// clean: NULL-terminated directories (relative to files/) removed before extracting, so no stale
// file survives an update; NULL keeps everything.
static int install_payload(const char *kind, const char *const *clean) {
    char asset_id[80], have_id[80] = "", id_path[PATH_MAX], asset[64];
    snprintf(asset, sizeof asset, "ff7fs/%s.id", kind);
    if (read_asset_text(asset, asset_id, sizeof asset_id) != 0) {
        LOGW("no %s in the APK", asset);
        return -1;
    }
    snprintf(id_path, sizeof id_path, "%s/ff7fs/%s.id", g_files, kind);
    read_text(id_path, have_id, sizeof have_id);
    if (strcmp(asset_id, have_id) == 0) return 0;

    LOGI("installing %s %s (was %s)", kind, asset_id, have_id[0] ? have_id : "none");
    unlink(id_path);
    for (; clean && *clean; clean++) {
        char dir[PATH_MAX];
        snprintf(dir, sizeof dir, "%s/%s", g_files, *clean);
        remove_tree(dir);
    }
    snprintf(asset, sizeof asset, "ff7fs/%s.tar", kind);
    int n = extract_tar(asset, g_files);
    if (n < 0) {
        LOGE("extracting %s failed", asset);
        return -1;
    }
    char line[96];
    snprintf(line, sizeof line, "%s\n", asset_id);
    write_file(id_path, line, strlen(line));
    LOGI("installed %s: %d files", kind, n);
    return 1;
}

// files/ff7fs/remove.txt (from mods.tar): retired files, one path per line relative to files/.
static void remove_retired(void) {
    char list[PATH_MAX], text[4096];
    snprintf(list, sizeof list, "%s/ff7fs/remove.txt", g_files);
    if (read_text(list, text, sizeof text) != 0) return;
    for (char *line = strtok(text, "\r\n"); line; line = strtok(NULL, "\r\n")) {
        if (!line[0] || line[0] == '/' || strstr(line, "..")) continue;
        char path[PATH_MAX];
        snprintf(path, sizeof path, "%s/%s", g_files, line);
        if (unlink(path) == 0) LOGI("removed retired %s", line);
    }
}

// ---------------------------------------------------------------------------- python

typedef void (*config_init_fn)(PyConfig *);
typedef PyStatus (*config_set_str_fn)(PyConfig *, wchar_t **, const char *);
typedef PyStatus (*config_set_argv_fn)(PyConfig *, Py_ssize_t, char *const *);
typedef PyStatus (*init_fn)(const PyConfig *);
typedef void (*config_clear_fn)(PyConfig *);
typedef int (*run_main_fn)(void);
typedef int (*status_exc_fn)(PyStatus);

static void *server_thread(void *arg) {
    (void)arg;
    static const char *const python_dirs[] = {"ff7fs/python", "ff7fs/server", "ff7fs/data", NULL};
    if (install_payload("python", python_dirs) < 0) return NULL;
    char home[PATH_MAX], script[PATH_MAX];
    snprintf(home, sizeof home, "%s/ff7fs/python", g_files);
    snprintf(script, sizeof script, "%s/ff7fs/server/ff7fs_server.py", g_files);
    if (access(script, R_OK) != 0) { LOGE("%s missing", script); return NULL; }

    void *py = dlopen("libpython3.14.so", RTLD_NOW | RTLD_GLOBAL);
    if (!py) { LOGE("dlopen libpython3.14.so: %s", dlerror()); return NULL; }
    config_init_fn init_isolated = (config_init_fn)dlsym(py, "PyConfig_InitIsolatedConfig");
    config_set_str_fn set_str = (config_set_str_fn)dlsym(py, "PyConfig_SetBytesString");
    config_set_argv_fn set_argv = (config_set_argv_fn)dlsym(py, "PyConfig_SetBytesArgv");
    init_fn initialize = (init_fn)dlsym(py, "Py_InitializeFromConfig");
    config_clear_fn clear = (config_clear_fn)dlsym(py, "PyConfig_Clear");
    run_main_fn run_main = (run_main_fn)dlsym(py, "Py_RunMain");
    status_exc_fn is_exc = (status_exc_fn)dlsym(py, "PyStatus_Exception");
    if (!init_isolated || !set_str || !set_argv || !initialize || !clear || !run_main || !is_exc) {
        LOGE("libpython3.14.so lacks the PyConfig API");
        return NULL;
    }

    char *argv[] = {script, "--host", "127.0.0.1", "--http-port", SERVER_PORT, "--https-port", "0", NULL};
    PyConfig config;
    init_isolated(&config);
    config.install_signal_handlers = 0;  // the process belongs to the game: leave its signals alone
    config.safe_path = 0;                // sys.path[0] = server/, as when run from a shell
    config.write_bytecode = 1;
    config.buffered_stdio = 0;           // isolated mode ignores PYTHONUNBUFFERED
    PyStatus st = set_argv(&config, 7, argv);
    if (!is_exc(st)) st = set_str(&config, &config.home, home);
    if (!is_exc(st)) st = set_str(&config, &config.run_filename, script);
    if (!is_exc(st)) st = initialize(&config);
    clear(&config);
    if (is_exc(st)) {
        LOGE("Python init failed: %s: %s", st.func ? st.func : "?", st.err_msg ? st.err_msg : "?");
        return NULL;
    }
    LOGI("server starting on " LOCAL_URL);
    int rc = run_main();  // returns only if the server stops; stdout/stderr go to logcat (python.*)
    LOGW("server exited with code %d", rc);
    return NULL;
}

// ---------------------------------------------------------------------------- entry point

static void write_server_url(const char *url) {
    char path[PATH_MAX], text[512];
    snprintf(path, sizeof path, "%s/ff7fs_server_url.txt", g_files);
    snprintf(text, sizeof text, "%s\n", url);
    write_file(path, text, strlen(text));
    snprintf(path, sizeof path, "%s/mp_client.json", g_files);
    snprintf(text, sizeof text, "{\"server_url\": \"%s\"}", url);
    write_file(path, text, strlen(text));
}

static void set_server_env(void) {
    // Set here, on the UI thread before UE4 starts its threads (setenv is not thread-safe).
    static const struct { const char *key, *rel; } dirs[] = {
        {"FF7FS_USERDATA_DIR", "ff7fs/userdata"},
        {"FF7FS_LOG_DIR", "ff7fs/userdata/logs"},
        {"FF7FS_CATALOG_PATH", "ff7fs/data/catalog.json"},
        {"FF7FS_CERT_DIR", "ff7fs/no-certs"},
        {"FF7FS_SETTINGS_INI", "ff7fs_settings.ini"},
    };
    char value[PATH_MAX];
    for (size_t i = 0; i < sizeof dirs / sizeof dirs[0]; i++) {
        snprintf(value, sizeof value, "%s/%s", g_files, dirs[i].rel);
        setenv(dirs[i].key, value, 1);
    }
    snprintf(value, sizeof value, "%s/ff7fs/userdata/logs", g_files);
    mkdirs(value);
    setenv("AIOHTTP_NO_EXTENSIONS", "1", 1);  // pure-Python aiohttp/msgpack: nothing native to build
    setenv("MSGPACK_PUREPYTHON", "1", 1);
}

static int get_paths(JNIEnv *env, jobject activity) {
    jclass cls = (*env)->GetObjectClass(env, activity);
    jmethodID get_files = (*env)->GetMethodID(env, cls, "getFilesDir", "()Ljava/io/File;");
    jmethodID get_assets = (*env)->GetMethodID(env, cls, "getAssets", "()Landroid/content/res/AssetManager;");
    jobject dir = get_files ? (*env)->CallObjectMethod(env, activity, get_files) : NULL;
    jobject assets = get_assets ? (*env)->CallObjectMethod(env, activity, get_assets) : NULL;
    if ((*env)->ExceptionCheck(env) || !dir || !assets) {
        (*env)->ExceptionClear(env);
        return -1;
    }
    jclass fcls = (*env)->GetObjectClass(env, dir);
    jmethodID abs = (*env)->GetMethodID(env, fcls, "getAbsolutePath", "()Ljava/lang/String;");
    jstring jpath = (jstring)(*env)->CallObjectMethod(env, dir, abs);
    if ((*env)->ExceptionCheck(env) || !jpath) {
        (*env)->ExceptionClear(env);
        return -1;
    }
    const char *path = (*env)->GetStringUTFChars(env, jpath, NULL);
    snprintf(g_files, sizeof g_files, "%s", path);
    (*env)->ReleaseStringUTFChars(env, jpath, path);
    g_assets_ref = (*env)->NewGlobalRef(env, assets);
    g_assets = AAssetManager_fromJava(env, g_assets_ref);
    return g_assets ? 0 : -1;
}

JNIEXPORT void JNICALL Java_com_epicgames_ue4_GameActivity_ff7fsHostOnCreate(JNIEnv *env, jclass cls, jobject activity) {
    (void)cls;
    if (g_started) return;  // onCreate can run again in the same process; the server keeps running
    g_started = 1;
    if (get_paths(env, activity) != 0) {
        LOGE("cannot resolve files dir / assets");
        return;
    }
    // Paks and Engine.ini must be in place before UE4 mounts them, so this part is synchronous.
    if (install_payload("mods", NULL) > 0) remove_retired();

    char override[512] = "";
    char path[PATH_MAX];
    snprintf(path, sizeof path, "%s/ff7fs/server_url_override.txt", g_files);
    if (read_text(path, override, sizeof override) == 0 && strncmp(override, "http", 4) == 0) {
        write_server_url(override);
        LOGI("server on the PC: %s (in-game server not started)", override);
        return;
    }
    write_server_url(LOCAL_URL);
    set_server_env();

    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, 8 * 1024 * 1024);  // the main-thread size Python expects
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_t thread;
    int err = pthread_create(&thread, &attr, server_thread, NULL);
    pthread_attr_destroy(&attr);
    if (err != 0) LOGE("pthread_create: %s", strerror(err));
    else pthread_setname_np(thread, "ff7fs_server");
}
