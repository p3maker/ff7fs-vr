// FF7FS prep app bridge: runs Python scripts (quest_prep/prep_pipeline.py) in the app's process
// with the embedded CPython, the same one the game carries (quest_host/).
//
//  - PrepBridge.nativeRun(home, argv) initializes CPython once (isolated config, no signal
//    handlers) and runs argv[0] as __main__ with sys.argv = argv. It returns the exit code; a
//    Python exception is reported through PrepBridge.call("error", traceback) and returns 1.
//  - Python calls back into Java with the built-in module _ff7fs_prep:
//        _ff7fs_prep.call(name, arg) -> str   ->   PrepBridge.call(String name, String arg)
//    (DexTool, Season art, progress). The GIL is released while Java runs; a Java exception
//    becomes a RuntimeError.
//  - sys.stdout and sys.stderr also go to the app's log screen (PrepBridge.call("log", line)),
//    besides logcat (python.stdout, python.stderr).

#include <android/log.h>
#include <jni.h>
#include <string.h>

#define PY_SSIZE_T_CLEAN
#include <Python.h>

#define TAG "FF7FS_PREP"
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, TAG, __VA_ARGS__)

static JavaVM *g_vm;
static jclass g_bridge;   // io.github.p3maker.ff7fsvr.PrepBridge
static jmethodID g_call;  // static String call(String, String)
static int g_python_ready;

// The runner, defined once in __main__ of the embedded interpreter.
static const char RUNNER[] =
    "import runpy, sys, traceback, _ff7fs_prep\n"
    "class _Tee:\n"
    "    def __init__(self, stream):\n"
    "        self.stream, self.buf = stream, ''\n"
    "    def write(self, text):\n"
    "        self.stream.write(text)\n"
    "        self.buf += text\n"
    "        while '\\n' in self.buf:\n"
    "            line, self.buf = self.buf.split('\\n', 1)\n"
    "            _ff7fs_prep.call('log', line)\n"
    "        return len(text)\n"
    "    def flush(self):\n"
    "        self.stream.flush()\n"
    "    def __getattr__(self, name):\n"
    "        return getattr(self.stream, name)\n"
    "sys.stdout, sys.stderr = _Tee(sys.stdout), _Tee(sys.stderr)\n"
    "def _ff7fs_run(argv):\n"
    "    sys.argv = list(argv)\n"
    "    try:\n"
    "        runpy.run_path(argv[0], run_name='__main__')\n"
    "        return 0\n"
    "    except SystemExit as exc:\n"
    "        return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)\n"
    "    except BaseException:\n"
    "        text = traceback.format_exc()\n"
    "        sys.stderr.write(text)\n"
    "        _ff7fs_prep.call('error', text)\n"
    "        return 1\n"
    "    finally:\n"
    "        sys.stdout.flush()\n"
    "        sys.stderr.flush()\n";

// ---------------------------------------------------------------------------- Python -> Java

static PyObject *to_python(JNIEnv *env, jstring s) {
    if (!s) return PyUnicode_FromString("");
    jsize n = (*env)->GetStringLength(env, s);
    const jchar *chars = (*env)->GetStringChars(env, s, NULL);
    int order = -1;  // UTF-16 little-endian, as Java strings in memory on arm64
    PyObject *out = PyUnicode_DecodeUTF16((const char *)chars, (Py_ssize_t)n * 2, "surrogatepass", &order);
    (*env)->ReleaseStringChars(env, s, chars);
    return out;
}

static PyObject *bridge_call(PyObject *self, PyObject *args) {
    (void)self;
    const char *name, *arg;
    if (!PyArg_ParseTuple(args, "ss", &name, &arg)) return NULL;
    JNIEnv *env;
    if ((*g_vm)->GetEnv(g_vm, (void **)&env, JNI_VERSION_1_6) != JNI_OK) {
        PyErr_SetString(PyExc_RuntimeError, "_ff7fs_prep.call: not on a Java thread");
        return NULL;
    }
    // json.dumps escapes non-ASCII, so modified UTF-8 is plain UTF-8 here.
    jstring jname = (*env)->NewStringUTF(env, name);
    jstring jarg = (*env)->NewStringUTF(env, arg);
    jstring result;
    jthrowable exc;
    Py_BEGIN_ALLOW_THREADS
    result = (jstring)(*env)->CallStaticObjectMethod(env, g_bridge, g_call, jname, jarg);
    exc = (*env)->ExceptionOccurred(env);
    if (exc) (*env)->ExceptionClear(env);
    Py_END_ALLOW_THREADS
    (*env)->DeleteLocalRef(env, jname);
    (*env)->DeleteLocalRef(env, jarg);
    if (exc) {
        jclass tcls = (*env)->FindClass(env, "java/lang/Throwable");
        jmethodID to_string = (*env)->GetMethodID(env, tcls, "toString", "()Ljava/lang/String;");
        jstring msg = (jstring)(*env)->CallObjectMethod(env, exc, to_string);
        if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
        PyObject *text = to_python(env, msg);
        PyErr_Format(PyExc_RuntimeError, "%s failed in Java: %S", name, text ? text : Py_None);
        Py_XDECREF(text);
        (*env)->DeleteLocalRef(env, exc);
        return NULL;
    }
    PyObject *out = to_python(env, result);
    if (result) (*env)->DeleteLocalRef(env, result);
    return out;
}

static PyMethodDef bridge_methods[] = {
    {"call", bridge_call, METH_VARARGS, "call(name, arg) -> str: PrepBridge.call(name, arg) in Java."},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef bridge_module = {
    PyModuleDef_HEAD_INIT, "_ff7fs_prep", "Calls into the FF7FS prep app (Java).", -1, bridge_methods,
    NULL, NULL, NULL, NULL,
};

static PyObject *init_bridge_module(void) { return PyModule_Create(&bridge_module); }

// ---------------------------------------------------------------------------- Java -> Python

JNIEXPORT jint JNI_OnLoad(JavaVM *vm, void *reserved) {
    (void)reserved;
    g_vm = vm;
    JNIEnv *env;
    if ((*vm)->GetEnv(vm, (void **)&env, JNI_VERSION_1_6) != JNI_OK) return JNI_ERR;
    jclass cls = (*env)->FindClass(env, "io/github/p3maker/ff7fsvr/PrepBridge");
    if (!cls) return JNI_ERR;
    g_bridge = (jclass)(*env)->NewGlobalRef(env, cls);
    g_call = (*env)->GetStaticMethodID(env, cls, "call", "(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;");
    return g_call ? JNI_VERSION_1_6 : JNI_ERR;
}

static int init_python(const char *home) {
    if (PyImport_AppendInittab("_ff7fs_prep", init_bridge_module) != 0) return -1;
    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.install_signal_handlers = 0;  // the process belongs to the app: leave its signals alone
    config.buffered_stdio = 0;
    config.write_bytecode = 1;
    PyStatus st = PyConfig_SetBytesString(&config, &config.home, home);
    if (!PyStatus_Exception(st)) st = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(st)) {
        LOGE("Python init failed: %s: %s", st.func ? st.func : "?", st.err_msg ? st.err_msg : "?");
        return -1;
    }
    int rc = PyRun_SimpleString(RUNNER);
    PyEval_SaveThread();  // later runs take the GIL with PyGILState_Ensure, from any thread
    return rc;
}

JNIEXPORT jint JNICALL Java_io_github_p3maker_ff7fsvr_PrepBridge_nativeRun(JNIEnv *env, jclass cls, jstring jhome,
                                                                          jobjectArray jargv) {
    (void)cls;
    if (!g_python_ready) {
        const char *home = (*env)->GetStringUTFChars(env, jhome, NULL);
        int rc = init_python(home);
        (*env)->ReleaseStringUTFChars(env, jhome, home);
        if (rc != 0) return -1;
        g_python_ready = 1;
    }
    PyGILState_STATE gil = PyGILState_Ensure();
    int code = 1;
    jsize argc = (*env)->GetArrayLength(env, jargv);
    PyObject *argv = PyList_New(argc);
    for (jsize i = 0; argv && i < argc; i++) {
        jstring s = (jstring)(*env)->GetObjectArrayElement(env, jargv, i);
        PyList_SET_ITEM(argv, i, to_python(env, s));
        (*env)->DeleteLocalRef(env, s);
    }
    PyObject *main = PyImport_AddModule("__main__");  // borrowed
    PyObject *run = main ? PyObject_GetAttrString(main, "_ff7fs_run") : NULL;
    PyObject *result = (run && argv) ? PyObject_CallOneArg(run, argv) : NULL;
    if (result) code = (int)PyLong_AsLong(result);
    else PyErr_Print();
    Py_XDECREF(result);
    Py_XDECREF(run);
    Py_XDECREF(argv);
    PyGILState_Release(gil);
    return code;
}
