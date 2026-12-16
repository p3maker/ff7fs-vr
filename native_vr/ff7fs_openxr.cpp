// FF7FS Quest 3 Native OpenXR Bridge (Phase 3: Dual-Layer 6DoF 3D VR + Flat 2D Original Menus/HUD)
// Built specifically for FF7: The First Soldier 1.0.28 (UE 4.25.2, arm64-v8a, OpenGL ES 3.1/3.2).
//
// Features:
//  - Exact sRGB color accuracy: OpenXR swapchains use GL_SRGB8_ALPHA8 and copy UE4's already-gamma-encoded
//    textures via glCopyImageSubData (zero double-gamma washout!).
//  - Dual-Layer 3D + Flat 2D UI (UEVR-style IStereoRenderTargetManager + Slate.DrawToVRRenderTarget=0):
//      * 2D Cinema Quad Mode: full 3200x1440 (FF7FS native calibrated 2.222:1 aspect) in XrCompositionLayerQuad
//      * 3D Stereo 6DoF VR Mode:
//          - Layer 0 (XrCompositionLayerProjection): pure 3D Stereo 6DoF World rendered by UE4 into its
//            separate VR render target (BufferedRenderTargetsRHI[0], 1600x1440 per eye, zero 2D UI).
//          - Layer 1 (XrCompositionLayerQuad, head-locked, alpha-blended): exact original FF7FS menus
//            and HUD rendered flat in 2D by Slate onto a transparent BackBuffer (g_captureFbo),
//            floating cleanly over the 3D world with zero stereo distortion!
//  - Native Quest 3 Touch Plus input via OpenXR Actions -> FAndroidInputInterface::NewControllerData[0].
//  - Hotkeys on Touch Plus:
//      * L3 + R3   : Recenter VR head origin / Cinema screen
//      * Left Menu : (In Battle VR) Toggle UI overlay + exclusive UI cursor mode (HUD hidden by default)
//      * R3        : (In Battle VR) Toggle First-Person <-> Third-Person VR camera
//      * L3        : (In Battle VR) Remapped to UE4 Right Thumbstick (Signal / Item Ping / Special Materia)

#include <algorithm>
#include <android/log.h>
#include <android/native_window.h>
#include <dirent.h>
#include <dlfcn.h>
#include <EGL/egl.h>
#include <GLES3/gl32.h>
#include <jni.h>
#include <link.h>
#include <pthread.h>
#include <signal.h>
#include <strings.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <utility>
#include <vector>

#define XR_USE_PLATFORM_ANDROID
#define XR_USE_GRAPHICS_API_OPENGL_ES
#include <openxr/openxr.h>
#include <openxr/openxr_platform.h>

#include <SLES/OpenSLES.h>
#include <SLES/OpenSLES_Android.h>
#include <sys/stat.h>

#define LOG_TAG "FF7FS_OXR"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO,  LOG_TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN,  LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)

namespace {

// 3200x1440: exact FF7FS 2.222:1 UI aspect ratio for 2D Cinema & HUD overlay
// 1664x1664 per eye (3328x1664 stereo RT): crisp Quest 3 near-square 3D VR resolution tuned for locked 72 FPS
constexpr int32_t kTargetWidth    = 3200;
constexpr int32_t kTargetHeight   = 1440;
constexpr int32_t kEyeWidth       = 1664;
constexpr int32_t kEyeHeight      = 1664;
constexpr int32_t kStereoRtWidth  = kEyeWidth * 2; // 3328
constexpr int32_t kStereoRtHeight = kEyeHeight;    // 1664

// Verified libUE4.so 1.0.28 arm64-v8a RVAs
constexpr uintptr_t kGotANativeWindowGetWidth    = 0x07d19078;
constexpr uintptr_t kGotANativeWindowGetHeight   = 0x07d19080;
constexpr uintptr_t kGotEglMakeCurrent           = 0x07d19a28;
constexpr uintptr_t kGotEglDestroyContext        = 0x07d19a38;
constexpr uintptr_t kGotEglCreateWindowSurface   = 0x07d19a50;
constexpr uintptr_t kGotEglQuerySurface          = 0x07d19a60;
constexpr uintptr_t kGotEglGetProcAddress        = 0x07d19ac8;
constexpr uintptr_t kGotEglSwapBuffers           = 0x07d19b08;
constexpr uintptr_t kGotGlBindFramebuffer        = 0x07d19c38;
constexpr uintptr_t kGotGlColorMask              = 0x07d19b78;
constexpr uintptr_t kGotGlBlendFuncSeparate      = 0x07d19b80;
constexpr uintptr_t kGotGlBlendFunc              = 0x07d19b90;
// R_AARCH64_JUMP_SLOT slCreateEngine (llvm-readelf -r libUE4.so): UE4 AudioMixerAndroid's OpenSL ES engine
constexpr uintptr_t kGotSlCreateEngine           = 0x07d19d28;

constexpr uintptr_t kRvaGEngine                  = 0x08015eb0; // UEngine* GEngine
constexpr uintptr_t kOffEngineStereoDevice       = 0xaf0;      // TSharedPtr<IStereoRendering>
constexpr uintptr_t kRvaMobileContentScaleVar    = 0x07e4e128; // TAutoConsoleVariable<float> r.MobileContentScaleFactor
constexpr uintptr_t kRvaSlateDrawToVrRtVar       = 0x07fc6d30; // TAutoConsoleVariable<float> Slate.DrawToVRRenderTarget

constexpr uintptr_t kRvaInputMutex               = 0x07eaf360;
constexpr uintptr_t kRvaDeviceMapping            = 0x07eaf388; // stride 0x50
constexpr uintptr_t kRvaOldControllerData        = 0x07eaf628; // stride 0x108
constexpr uintptr_t kRvaNewControllerData        = 0x07eafe68; // stride 0x108
constexpr uintptr_t kRvaAllowControllers         = 0x07d22118;
// FStAnalogCursor::HandleAnalogInputEvent (0x6356a3c) vtable slot in .data.rel.ro
constexpr uintptr_t kVtblAnalogCursorHandleAnalog = 0x079b2ac8;
// Same vtable (IInputProcessor order: 2 destructors, Tick, HandleKeyDownEvent, HandleKeyUpEvent,
// HandleAnalogInputEvent, ...; tools/arm64_vtable.py 79b2a90): HandleKeyDownEvent 0x6355c20,
// HandleKeyUpEvent 0x635638c. The gamepad A click of the game's gamepad-mouse mode goes through them.
constexpr uintptr_t kVtblAnalogCursorHandleKeyDown = 0x079b2ab8;
constexpr uintptr_t kVtblAnalogCursorHandleKeyUp   = 0x079b2ac0;
// EKeys::Gamepad_RightY global FKey (FName at +0, verified from 0x6356af8 GOT 0x7d0fe90)
constexpr uintptr_t kRvaKeyGamepadRightY          = 0x07ead3f0;

// Original function pointers
using FnAnalogCursorHandleAnalog = bool (*)(void*, void*, const void*);
using FnANativeWindowGetDim    = int32_t (*)(ANativeWindow*);
using FnEglCreateWindowSurface = EGLSurface (*)(EGLDisplay, EGLConfig, EGLNativeWindowType, const EGLint*);
using FnEglQuerySurface        = EGLBoolean (*)(EGLDisplay, EGLSurface, EGLint, EGLint*);
using FnEglMakeCurrent         = EGLBoolean (*)(EGLDisplay, EGLSurface, EGLSurface, EGLContext);
using FnEglDestroyContext      = EGLBoolean (*)(EGLDisplay, EGLContext);
using FnEglSwapBuffers         = EGLBoolean (*)(EGLDisplay, EGLSurface);
using FnEglGetProcAddress      = __eglMustCastToProperFunctionPointerType (*)(const char*);
using FnGlBindFramebuffer      = void (*)(GLenum, GLuint);
using FnGlColorMask            = void (*)(GLboolean, GLboolean, GLboolean, GLboolean);
using FnGlBlendFuncSeparate    = void (*)(GLenum, GLenum, GLenum, GLenum);
using FnGlBlendFunc            = void (*)(GLenum, GLenum);
using FnGlDrawBuffers          = void (*)(GLsizei, const GLenum*);
using FnGlReadBuffer           = void (*)(GLenum);
using FnGlInvalidateFB         = void (*)(GLenum, GLsizei, const GLenum*);
using FnGlCopyImageSubData     = void (*)(GLuint, GLenum, GLint, GLint, GLint, GLint,
                                          GLuint, GLenum, GLint, GLint, GLint, GLint,
                                          GLsizei, GLsizei, GLsizei);

FnANativeWindowGetDim    g_origGetWidth             = nullptr;
FnANativeWindowGetDim    g_origGetHeight            = nullptr;
FnEglCreateWindowSurface g_origEglCreateWindowSurf  = nullptr;
FnEglQuerySurface        g_origEglQuerySurface      = nullptr;
FnEglMakeCurrent         g_origEglMakeCurrent       = nullptr;
FnEglDestroyContext      g_origEglDestroyContext    = nullptr;
FnEglSwapBuffers         g_origEglSwapBuffers       = nullptr;
FnEglGetProcAddress      g_origEglGetProcAddress    = nullptr;
FnGlBindFramebuffer      g_origGlBindFramebuffer    = nullptr;
FnGlColorMask            g_origGlColorMask          = nullptr;
FnGlBlendFuncSeparate    g_origGlBlendFuncSeparate  = nullptr;
FnGlBlendFunc            g_origGlBlendFunc          = nullptr;
FnAnalogCursorHandleAnalog g_origAnalogCursorHandleAnalog = nullptr;
FnAnalogCursorHandleAnalog g_origAnalogCursorHandleKeyDown = nullptr;
FnAnalogCursorHandleAnalog g_origAnalogCursorHandleKeyUp   = nullptr;
FnGlDrawBuffers          g_origGlDrawBuffers        = nullptr;
FnGlReadBuffer           g_origGlReadBuffer         = nullptr;
FnGlInvalidateFB         g_origGlInvalidateFB       = nullptr;
FnGlInvalidateFB         g_origGlDiscardFB          = nullptr;
FnGlCopyImageSubData     g_pfnCopyImageSubData      = nullptr;

// Global JNI / UE4 state
JavaVM*   g_vm             = nullptr;
jobject   g_activity       = nullptr;
uintptr_t g_ue4Base        = 0;
bool      g_hooksInstalled = false;

// Mode switch: automatic — 2D Cinema in Title/Lobby/Menus, 3D Stereo 6DoF VR in Battle!
// In Battle VR, HUD/UI Layer 1 is hidden by default and toggled via Left Menu (exclusive UI cursor mode),
// and First-Person <-> Third-Person VR camera is toggled via Right Thumbstick click (R3).
std::atomic<bool>  g_stereoMode{false};
std::atomic<bool>  g_vrUiCursorMode{false};
std::atomic<bool>  g_vrFirstPerson{false};
std::atomic<bool>  g_vrSpectatorCam{false};
std::atomic<bool>  g_vrAdsHeld{false};
std::atomic<bool>  g_vrAdsActive{false};
std::atomic<bool>  g_vrAdsLeftAim{false};
std::atomic<bool>  g_vrPickupListOpen{false};
// Battle HUD (Left Menu) open: is the laser over a visible HUD element? Sampled from the HUD capture
// texture on the GL thread. Off an element, gamepad buttons skip the HUD cursor and reach the game
// (A jumps); on one, A clicks it.
std::atomic<bool>  g_hudPointerOnElement{false};
std::atomic<float> g_hudPointerU{0.5f};
std::atomic<float> g_hudPointerV{0.5f};
bool               g_hudKeyDownToCursor = false;  // a key down went to the HUD cursor: send its key up too
// Left Trigger / Left Grip held in Battle VR (materia charge / aim): the Right Stick vertical axis drives
// the game camera pitch, which sets the materia target distance with a gamepad, even while the HUD is
// open or the first-person pitch follows the head.
std::atomic<bool>  g_vrMateriaAimHeld{false};
std::atomic<float> g_lastRawHeadYaw{0.0f};
std::atomic<float> g_fpLastGamePitch{0.0f};
std::atomic<float> g_fpLastHmdPitch{0.0f};
std::atomic<bool>  g_fpPitchSampleValid{false};
std::atomic<float> g_fpLastGameYaw{0.0f};
std::atomic<float> g_fpLastRelHeadYaw{0.0f};
std::atomic<bool>  g_fpYawSampleValid{false};
std::atomic<int32_t> g_fpHeadYawCompFrames{0};
std::atomic<bool>  g_stereoRenderedThisFrame{false};
// Meta Quest official Comfort Vignette (3D VR Battle ONLY): 0=Off, 1=Light, 2=Standard (Meta default), 3=Strong
std::atomic<int32_t> g_vrComfortVignetteMode{2};
std::atomic<float>   g_vrVignetteIntensity{0.0f};
// Signaled by Lua when any in-battle menu cursor (Pre-Combat Lobby, Map, Pause, Options, etc.) is active
std::atomic<bool>    g_vrMenuCursorActive{false};

void write_vr_ui_cursor_mode(bool active) {
    g_vrUiCursorMode.store(active, std::memory_order_release);
    if (FILE* f = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ui_cursor_mode.txt", "w")) {
        std::fputs(active ? "1" : "0", f);
        std::fclose(f);
    }
}

void write_vr_first_person(bool active) {
    g_vrFirstPerson.store(active, std::memory_order_release);
    if (FILE* f = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_first_person.txt", "w")) {
        std::fputs(active ? "1" : "0", f);
        std::fclose(f);
    }
}

void write_vr_spectator_cam(bool active) {
    g_vrSpectatorCam.store(active, std::memory_order_release);
    if (FILE* f = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_spec_cam.txt", "w")) {
        std::fputs(active ? "1" : "0", f);
        std::fclose(f);
    }
    if (!active) {
        if (FILE* of = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_spec_orbit.txt", "w")) {
            std::fputs("0 0", of);
            std::fclose(of);
        }
    }
}
std::atomic<int32_t> g_stereoEyeW{kEyeWidth};
std::atomic<int32_t> g_stereoEyeH{kEyeHeight};

// Dual-layer separate 3D scene texture captured in IStereoRendering::RenderTexture_RenderThread
std::atomic<GLuint>   g_stereoSceneTex{0};
std::atomic<int32_t>  g_stereoSceneW{0};
std::atomic<int32_t>  g_stereoSceneH{0};
std::atomic<uint64_t> g_stereoSceneSeq{0};

// GLES capture state (RenderThread / RHIThread owning EGL context)
EGLDisplay g_renderDisplay   = EGL_NO_DISPLAY;
EGLContext g_renderContext   = EGL_NO_CONTEXT;
EGLSurface g_windowSurface   = EGL_NO_SURFACE;
pthread_t  g_renderThread    = 0;
bool       g_hasRenderThread = false;

GLuint     g_captureFbo      = 0;
GLuint     g_captureColor    = 0;
GLuint     g_captureDepth    = 0;
GLuint     g_sceneReadFbo    = 0;
GLuint     g_sceneConvFbo    = 0;
GLuint     g_sceneConvTex    = 0;
GLuint     g_vignetteProg    = 0;
GLuint     g_vignetteVao     = 0;
GLint      g_vignetteLocFov  = -1;
GLint      g_vignetteLocPar  = -1;
bool       g_vignetteFailed  = false;
int32_t    g_sceneConvW      = 0;
int32_t    g_sceneConvH      = 0;
GLint      g_lastSceneFmt    = 0;
GLuint     g_lastSceneFmtTex = 0;
uint64_t   g_lastSeenSceneSeq = 0;
int        g_staleSceneFrames = 100;
int32_t    g_capW            = kTargetWidth;
int32_t    g_capH            = kTargetHeight;

thread_local bool   t_inOxrBlit     = false;
thread_local GLuint t_logicalDrawFb = 0;
thread_local GLuint t_logicalReadFb = 0;

// Thread-safe shared OpenXR view poses between RenderThread (xrLocateViews) and GameThread (IStereoRendering)
pthread_mutex_t g_viewsMtx = PTHREAD_MUTEX_INITIALIZER;
pthread_mutex_t g_xrLocateMtx = PTHREAD_MUTEX_INITIALIZER;

struct SubmittedPoseFrame {
    XrView views[2];
    float originYaw = 0.0f;
    float gamePitch = 0.0f;
    bool adsBaseValid = false;
    XrQuaternionf adsBaseOri = {0.0f, 0.0f, 0.0f, 1.0f};
};

struct SharedXrViews {
    bool valid = false;
    XrView views[2];
    XrView gameUsedViews[2];
    XrTime lastDisplayTime = 0;
    XrDuration lastDisplayPeriod = 13888889; // 72 Hz default (~13.89 ms)
    bool hasOrigin = false;
    XrVector3f originPos = {0.0f, 0.0f, 0.0f};
    float originYaw = 0.0f; // OpenXR yaw (rad around +Y)
    bool adsHeadBaseValid = false;
    XrQuaternionf adsHeadBaseOri = {0.0f, 0.0f, 0.0f, 1.0f};

    // Frame-accurate FIFO pose queue (GameThread pushes on eye==1; RenderThread pops on eglSwapBuffers)
    // Eliminates 1-frame GameThread/RenderThread TimeWarp pose mismatch & head-turn judder at 72 FPS!
    static constexpr int kPoseQueueCap = 8;
    static constexpr int kMaxQueuedFrames = 4;
    SubmittedPoseFrame poseQueue[kPoseQueueCap];
    int qHead = 0;
    int qCount = 0;
    uint32_t qPopCount = 0;
    uint32_t qDropCount = 0;
    uint32_t qEmptyCount = 0;
    bool hasLastSubmitted = false;
    SubmittedPoseFrame lastSubmitted;
} g_sharedViews;

// OpenXR state
struct OxrSwapchainSet {
    XrSwapchain handle = XR_NULL_HANDLE;
    int32_t width = 0;
    int32_t height = 0;
    std::vector<XrSwapchainImageOpenGLESKHR> images;
    std::vector<GLuint> fbos;
};

struct OxrState {
    bool initialized = false;
    bool failed = false;
    bool sessionRunning = false;
    bool exitRequested = false;
    XrSessionState sessionState = XR_SESSION_STATE_UNKNOWN;

    XrInstance instance = XR_NULL_HANDLE;
    XrSystemId systemId = XR_NULL_SYSTEM_ID;
    XrSession session = XR_NULL_HANDLE;
    XrSpace localSpace = XR_NULL_HANDLE;
    XrSpace viewSpace = XR_NULL_HANDLE;

    int64_t swapFormat = GL_SRGB8_ALPHA8;
    OxrSwapchainSet quadSwap;
    OxrSwapchainSet eyeSwap[2];

    // [FF7FS local preservation] Comfort vignette as its own projection layer, excluded from Quest
    // recordings/screenshots/casting via XR_FB_composition_layer_secure_content (the headset still shows
    // it). Off (settings.ini [VR] hide_vignette_in_recordings = false) or extension missing: the vignette
    // is drawn into the eye images as before.
    bool vignetteLayerEnabled = false;
    OxrSwapchainSet vigSwap[2];

    // Quad pose in LOCAL space (3200x1440 = 2.222222:1 ultrawide cinema, comfortable eye reach)
    bool quadPlaced = false;
    XrPosef quadPose = {{0.0f, 0.0f, 0.0f, 1.0f}, {0.0f, -0.14f, -2.15f}};
    XrExtent2Df quadSize = {2.20f, 0.990f}; // exact 3200:1440 aspect (zero distortion)

    // Toggleable Battle HUD quad anchor (free yaw + pitch where user last looked, zero roll!)
    bool  hudQuadPlaced = false;
    float hudQuadYaw = 0.0f;
    float hudQuadPitch = 0.0f;

    // Touch Plus Actions
    XrActionSet actionSet = XR_NULL_HANDLE;
    XrAction actLeftStick = XR_NULL_HANDLE;
    XrAction actRightStick = XR_NULL_HANDLE;
    XrAction actLeftTrigger = XR_NULL_HANDLE;
    XrAction actRightTrigger = XR_NULL_HANDLE;
    XrAction actLeftGrip = XR_NULL_HANDLE;
    XrAction actRightGrip = XR_NULL_HANDLE;
    XrAction actBtnA = XR_NULL_HANDLE;
    XrAction actBtnB = XR_NULL_HANDLE;
    XrAction actBtnX = XR_NULL_HANDLE;
    XrAction actBtnY = XR_NULL_HANDLE;
    XrAction actBtnL3 = XR_NULL_HANDLE;
    XrAction actBtnR3 = XR_NULL_HANDLE;
    XrAction actBtnMenu = XR_NULL_HANDLE;
    XrAction actRightAimPose = XR_NULL_HANDLE;
    XrSpace  rightAimSpace = XR_NULL_HANDLE;

    bool recenterLatch = false;
    bool menuPrev = false;
    bool r3Prev = false;
    bool r3PendingSingle = false;
    XrTime r3FirstReleaseTime = 0;
    bool specOrbitNonZero = false;
    bool r3ConsumedByRecenter = false;
    bool l3ConsumedByRecenter = false;
    float fpPitchSign = 1.0f;
    float fpPrevGamePitch = 0.0f;
    float fpPrevPitchErr = 0.0f;
    float fpPrevPitchCmd = 0.0f;
    int   fpWrongSignStreak = 0;
    float fpYawSign = 1.0f;
    float fpPrevGameYaw = 0.0f;
    float fpPrevYawErr = 0.0f;
    float fpPrevYawCmd = 0.0f;
    int   fpWrongYawSignStreak = 0;
    bool  adsAimActive = false;
    float adsRoomToWorldYaw = 0.0f;
    float adsPitchNudge = 0.0f;
    float adsFiltYaw = 0.0f;
    float adsFiltPitch = 0.0f;
    bool  adsFiltInit = false;
    int8_t pickupRsyDir = 0;
    uint64_t frameCounter = 0;
} g_oxr;

// ---------------------------------------------------------------------------
// UE 4.25.2 Math helpers (Left-Handed Z-Up, Row-Vector FMatrix)
// ---------------------------------------------------------------------------

struct FVector { float X, Y, Z; };
struct FVector2D { float X, Y; };
struct FRotator { float Pitch, Yaw, Roll; }; // degrees
struct FQuat { float X, Y, Z, W; };
struct FIntRect { int32_t MinX, MinY, MaxX, MaxY; };
struct alignas(16) FMatrix { float M[4][4]; };

constexpr float kDegToRad = 3.14159265358979323846f / 180.0f;
constexpr float kRadToDeg = 180.0f / 3.14159265358979323846f;

FQuat quat_mul(const FQuat& a, const FQuat& b) {
    return {
        a.W * b.X + a.X * b.W + a.Y * b.Z - a.Z * b.Y,
        a.W * b.Y - a.X * b.Z + a.Y * b.W + a.Z * b.X,
        a.W * b.Z + a.X * b.Y - a.Y * b.X + a.Z * b.W,
        a.W * b.W - a.X * b.X - a.Y * b.Y - a.Z * b.Z
    };
}

FVector quat_rotate(const FQuat& q, const FVector& v) {
    // v' = v + 2*q.W*(q.xyz x v) + 2*(q.xyz x (q.xyz x v))
    float tx = 2.0f * (q.Y * v.Z - q.Z * v.Y);
    float ty = 2.0f * (q.Z * v.X - q.X * v.Z);
    float tz = 2.0f * (q.X * v.Y - q.Y * v.X);
    return {
        v.X + q.W * tx + (q.Y * tz - q.Z * ty),
        v.Y + q.W * ty + (q.Z * tx - q.X * tz),
        v.Z + q.W * tz + (q.X * ty - q.Y * tx)
    };
}

// UE4 FRotator::Quaternion() exact formula
FQuat rotator_to_quat(const FRotator& r) {
    float hp = r.Pitch * 0.5f * kDegToRad;
    float hy = r.Yaw   * 0.5f * kDegToRad;
    float hr = r.Roll  * 0.5f * kDegToRad;
    float sp = std::sin(hp), cp = std::cos(hp);
    float sy = std::sin(hy), cy = std::cos(hy);
    float sr = std::sin(hr), cr = std::cos(hr);
    return {
        cr * sp * sy - sr * cp * cy,
        -cr * sp * cy - sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
        cr * cp * cy + sr * sp * sy
    };
}

// UE4 FQuat::Rotator() exact formula
FRotator quat_to_rotator(const FQuat& q) {
    float singularityTest = q.Z * q.X - q.W * q.Y;
    float yawY = 2.0f * (q.W * q.Z + q.X * q.Y);
    float yawX = 1.0f - 2.0f * (q.Y * q.Y + q.Z * q.Z);
    float pitch, yaw, roll;
    constexpr float kSing = 0.4999995f;
    if (singularityTest < -kSing) {
        pitch = -90.0f;
        yaw = std::atan2(yawY, yawX) * kRadToDeg;
        roll = -yaw - 2.0f * std::atan2(q.X, q.W) * kRadToDeg;
    } else if (singularityTest > kSing) {
        pitch = 90.0f;
        yaw = std::atan2(yawY, yawX) * kRadToDeg;
        roll = yaw - 2.0f * std::atan2(q.X, q.W) * kRadToDeg;
    } else {
        pitch = std::asin(2.0f * singularityTest) * kRadToDeg;
        yaw = std::atan2(yawY, yawX) * kRadToDeg;
        roll = std::atan2(-2.0f * (q.W * q.X + q.Y * q.Z),
                          1.0f - 2.0f * (q.X * q.X + q.Y * q.Y)) * kRadToDeg;
    }
    return {pitch, yaw, roll};
}

// OpenXR right-handed Y-up quaternion -> UE4 left-handed Z-up quaternion
FQuat openxr_to_ue_quat(const XrQuaternionf& q) {
    return {-q.z, q.x, q.y, -q.w};
}

FVector openxr_to_ue_pos(const XrVector3f& p, float worldToMeters) {
    return {-p.z * worldToMeters, p.x * worldToMeters, p.y * worldToMeters};
}

float norm_angle_180(float deg) {
    deg = std::fmod(deg, 360.0f);
    if (deg > 180.0f) deg -= 360.0f;
    if (deg < -180.0f) deg += 360.0f;
    return deg;
}

// ---------------------------------------------------------------------------
// UE 4.25.2 ARM64 IStereoRenderTargetManager (10 slots, NO virtual destructor!)
// Verified against libUE4.so 1.0.28:
//   0x489b408, 0x569ad60, 0x569b2f0, 0x569bbfc, 0x569bff0, 0x489ba44, 0x489ba78
// ---------------------------------------------------------------------------

void ensure_capture_fbo();

class FF7FSRenderTargetManager {
public:
    // NO virtual destructor! Slot 0 (+0x00) MUST be ShouldUseSeparateRenderTarget.
    virtual bool ShouldUseSeparateRenderTarget() const {                          // slot 0 (+0x00)
        return g_stereoMode.load(std::memory_order_relaxed) && g_oxr.sessionRunning;
    }
    virtual void UpdateViewport(bool /*bUseSeparateRenderTarget*/,
                                const void* /*Viewport*/,
                                void* /*ViewportWidget*/) {}                      // slot 1 (+0x08)
    virtual void CalculateRenderTargetSize(const void* /*Viewport*/,
                                           uint32_t& InOutSizeX,
                                           uint32_t& InOutSizeY) {                // slot 2 (+0x10)
        InOutSizeX = static_cast<uint32_t>(kStereoRtWidth);
        InOutSizeY = static_cast<uint32_t>(kStereoRtHeight);
        static bool s_logged = false;
        if (!s_logged) {
            s_logged = true;
            LOGI("IStereoRenderTargetManager::CalculateRenderTargetSize -> %ux%u (%dx%d per eye)",
                 InOutSizeX, InOutSizeY, kEyeWidth, kEyeHeight);
        }
    }
    virtual bool NeedReAllocateViewportRenderTarget(const void* /*Viewport*/) {   // slot 3 (+0x18)
        return false;
    }
    virtual bool NeedReAllocateShadingRateTexture(const void* /*Tex*/) {          // slot 4 (+0x20)
        return false;
    }
    virtual bool NeedReAllocateDepthTexture(const void* /*Tex*/) {                // slot 5 (+0x28)
        return false;
    }
    virtual uint32_t GetNumberOfBufferedFrames() const {                          // slot 6 (+0x30)
        return 1;
    }
    virtual bool AllocateRenderTargetTexture(uint32_t /*Index*/, uint32_t /*SizeX*/, uint32_t /*SizeY*/,
                                             uint8_t /*Format*/, uint32_t /*NumMips*/, uint32_t /*Flags*/,
                                             uint32_t /*TargetableFlags*/, void* /*OutTarget*/,
                                             void* /*OutShaderRes*/, uint32_t /*NumSamples*/) { // slot 7 (+0x38)
        // Return false so FSceneViewport::InitDynamicRHI (0x569c004) creates a standard FOpenGLTexture2D!
        return false;
    }
    virtual bool AllocateShadingRateTexture(uint32_t, uint32_t, uint32_t, uint8_t, uint32_t,
                                            uint32_t, uint32_t, void*, uint32_t&, uint32_t&) { // slot 8 (+0x40)
        return false;
    }
    virtual bool AllocateDepthTexture(uint32_t, uint32_t, uint32_t, uint8_t, uint32_t,
                                      uint32_t, uint32_t, void*, void*, uint32_t) {            // slot 9 (+0x48)
        return false;
    }
};

FF7FSRenderTargetManager g_rtManager;

// Battle HUD open: is the laser over a visible HUD element? Reads a small block of the HUD capture
// (transparent where nothing is drawn) a few pixels up-left of the pointer tip, where the arrow cursor
// Slate draws at the tip never reaches. Runs on the GL thread before the capture is cleared, every
// third frame and only while the HUD is open.
void sample_hud_pointer_element() {
    if (!g_vrUiCursorMode.load(std::memory_order_relaxed) || g_captureFbo == 0) {
        g_hudPointerOnElement.store(false, std::memory_order_relaxed);
        return;
    }
    static uint32_t s_frame = 0;
    if ((s_frame++ % 3) != 0) return;
    constexpr int kOffset = 10, kBlock = 6, kAlphaMin = 40;
    int x = static_cast<int>(g_hudPointerU.load(std::memory_order_relaxed) * g_capW) - kOffset - kBlock;
    int y = static_cast<int>((1.0f - g_hudPointerV.load(std::memory_order_relaxed)) * g_capH) + kOffset;  // GL rows grow upward
    x = std::max(0, std::min(g_capW - kBlock, x));
    y = std::max(0, std::min(g_capH - kBlock, y));
    uint8_t px[kBlock * kBlock * 4];
    t_inOxrBlit = true;
    GLint prevRead = 0;
    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &prevRead);
    g_origGlBindFramebuffer(GL_READ_FRAMEBUFFER, g_captureFbo);
    glReadPixels(x, y, kBlock, kBlock, GL_RGBA, GL_UNSIGNED_BYTE, px);
    g_origGlBindFramebuffer(GL_READ_FRAMEBUFFER, static_cast<GLuint>(prevRead));
    t_inOxrBlit = false;
    int maxAlpha = 0;
    for (int i = 0; i < kBlock * kBlock; ++i) maxAlpha = std::max(maxAlpha, static_cast<int>(px[i * 4 + 3]));
    bool onElement = maxAlpha >= kAlphaMin;
    if (onElement != g_hudPointerOnElement.load(std::memory_order_relaxed)) {
        g_hudPointerOnElement.store(onElement, std::memory_order_relaxed);
        LOGI("[VR_UI] Laser %s a HUD element (alpha %d): A %s", onElement ? "on" : "off", maxAlpha,
             onElement ? "clicks it" : "goes to the game (jump)");
    }
}

void clear_capture_fbo_transparent() {
    ensure_capture_fbo();
    if (g_captureFbo == 0) return;

    t_inOxrBlit = true;
    GLint prevDrawFb = 0;
    GLfloat prevClearColor[4] = {0, 0, 0, 0};
    GLboolean prevScissor = glIsEnabled(GL_SCISSOR_TEST);
    GLboolean prevColorMask[4] = {GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE};
    GLboolean prevDepthMask = GL_TRUE;
    GLint prevStencilMask = 0xFF;

    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &prevDrawFb);
    glGetFloatv(GL_COLOR_CLEAR_VALUE, prevClearColor);
    glGetBooleanv(GL_COLOR_WRITEMASK, prevColorMask);
    glGetBooleanv(GL_DEPTH_WRITEMASK, &prevDepthMask);
    glGetIntegerv(GL_STENCIL_WRITEMASK, &prevStencilMask);

    glDisable(GL_SCISSOR_TEST);
    if (g_origGlColorMask) g_origGlColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    else                   glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    glDepthMask(GL_TRUE);
    glStencilMask(0xFF);
    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, g_captureFbo);
    glClearColor(0.0f, 0.0f, 0.0f, 0.0f);
    glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT | GL_STENCIL_BUFFER_BIT);

    // Restore GL state so UE4's FOpenGLContextState cache stays 100% consistent
    glClearColor(prevClearColor[0], prevClearColor[1], prevClearColor[2], prevClearColor[3]);
    glDepthMask(prevDepthMask);
    glStencilMask(static_cast<GLuint>(prevStencilMask));
    if (g_origGlColorMask) g_origGlColorMask(prevColorMask[0], prevColorMask[1], prevColorMask[2], prevColorMask[3]);
    else                   glColorMask(prevColorMask[0], prevColorMask[1], prevColorMask[2], prevColorMask[3]);
    if (prevScissor) glEnable(GL_SCISSOR_TEST);
    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, static_cast<GLuint>(prevDrawFb));
    t_inOxrBlit = false;
}

// ---------------------------------------------------------------------------
// UE 4.25.2 ARM64 IStereoRendering implementation (verified slots 0..28)
// ---------------------------------------------------------------------------

struct FakeRefController {
    void* vtable;
    std::atomic<int32_t> sharedCount;
    std::atomic<int32_t> weakCount;
};

void refctrl_noop(void*) {}
void* g_fakeRefCtrlVtable[4] = {
    reinterpret_cast<void*>(refctrl_noop), // ~FReferenceControllerBase()
    reinterpret_cast<void*>(refctrl_noop), // deleting dtor
    reinterpret_cast<void*>(refctrl_noop), // DestroyObject()
    reinterpret_cast<void*>(refctrl_noop),
};
FakeRefController g_fakeRefCtrl = { g_fakeRefCtrlVtable, {1000000}, {1000000} };

// Pure C++ struct matching UE 4.25.2 ARM64 Itanium ABI vtable for IStereoRendering (29 slots)
class FF7FSStereoDevice {
public:
    virtual ~FF7FSStereoDevice() = default;                                       // slots 0, 1 (+0x00, +0x08)
    virtual bool IsStereoEnabled() const {                                        // slot 2 (+0x10)
        return g_stereoMode.load(std::memory_order_relaxed) && g_oxr.sessionRunning;
    }
    virtual bool IsStereoEnabledOnNextFrame() const {                             // slot 3 (+0x18)
        return IsStereoEnabled();
    }
    virtual bool EnableStereo(bool stereo) {                                      // slot 4 (+0x20)
        g_stereoMode.store(stereo, std::memory_order_relaxed);
        LOGI("IStereoRendering::EnableStereo(%d)", stereo ? 1 : 0);
        return IsStereoEnabled();
    }
    virtual int32_t GetDesiredNumberOfViews(bool bStereoRequested) const {        // slot 5 (+0x28)
        // Always return 2 when bStereoRequested=true so ULocalPlayer::PostInitProperties
        // allocates BOTH ViewStates[0] (Left Eye) and ViewStates[1] (Right Eye) at startup!
        static bool s_logged = false;
        int32_t n = bStereoRequested ? 2 : 1;
        if (bStereoRequested && !s_logged) {
            s_logged = true;
            LOGI("GetDesiredNumberOfViews(true) -> %d (allocating stereo ViewStates)", n);
        }
        return n;
    }
    virtual int32_t GetViewPassForIndex(bool bStereoRequested, uint32_t idx) const { // slot 6 (+0x30)
        if (!bStereoRequested || !IsStereoEnabled()) return 0; // eSSP_FULL
        return (idx == 0) ? 1 : 2; // eSSP_LEFT_EYE : eSSP_RIGHT_EYE
    }
    virtual uint32_t GetViewIndexForPass(int32_t pass) const {                    // slot 7 (+0x38)
        return (pass == 2) ? 1u : 0u;
    }
    virtual bool IsStereoEyePass(int32_t pass) const { return pass != 0; }        // slot 8 (+0x40)
    virtual bool IsStereoEyeView(const void* view) const {                        // slot 9 (+0x48)
        return view && (*reinterpret_cast<const int32_t*>(static_cast<const uint8_t*>(view) + 0xad0) != 0);
    }
    virtual bool IsPrimaryPass(int32_t pass) const { return pass < 2; }           // slot 10 (+0x50)
    virtual bool IsPrimaryView(const void* view) const {                          // slot 11 (+0x58)
        return !view || (*reinterpret_cast<const int32_t*>(static_cast<const uint8_t*>(view) + 0xad0) < 2);
    }
    virtual bool IsSecondaryPass(int32_t pass) const { return pass > 1; }         // slot 12 (+0x60)
    virtual bool IsSecondaryView(const void* view) const {                        // slot 13 (+0x68)
        return view && (*reinterpret_cast<const int32_t*>(static_cast<const uint8_t*>(view) + 0xad0) > 1);
    }
    virtual bool IsExtraPass(int32_t pass) const { return pass > 2; }             // slot 14 (+0x70)
    virtual bool IsExtraView(const void* view) const {                            // slot 15 (+0x78)
        return view && (*reinterpret_cast<const int32_t*>(static_cast<const uint8_t*>(view) + 0xad0) > 2);
    }
    virtual bool IsInstancedStereo() const { return false; }                      // slot 16 (+0x80)

    virtual void AdjustViewRect(int32_t pass, int32_t& X, int32_t& Y,
                                uint32_t& SizeX, uint32_t& SizeY) const {         // slot 17 (+0x88)
        static int32_t s_lastLoggedW = 0, s_lastLoggedH = 0;
        if (pass == 1 || pass == 2) {
            int32_t origX = X;
            uint32_t origW = SizeX;
            SizeX = SizeX / 2;
            if (pass == 2) {
                X += static_cast<int32_t>(SizeX);
            }
            if (SizeX > 0 && SizeY > 0) {
                g_stereoEyeW.store(static_cast<int32_t>(SizeX), std::memory_order_relaxed);
                g_stereoEyeH.store(static_cast<int32_t>(SizeY), std::memory_order_relaxed);
            }
            if (static_cast<int32_t>(SizeX) != s_lastLoggedW || static_cast<int32_t>(SizeY) != s_lastLoggedH) {
                s_lastLoggedW = static_cast<int32_t>(SizeX);
                s_lastLoggedH = static_cast<int32_t>(SizeY);
                LOGI("AdjustViewRect stereo: pass=%d X:%d->%d Y:%d W:%u->%u H:%u",
                     pass, origX, X, Y, origW, SizeX, SizeY);
            }
        }
    }
    virtual void SetFinalViewRect(int32_t, const FIntRect&) {}                    // slot 18 (+0x90)
    virtual FVector2D GetTextSafeRegionBounds() const {                           // slot 19 (+0x98)
        return {0.85f, 0.85f};
    }

    virtual void CalculateStereoViewOffset(int32_t pass, FRotator& ViewRotation,
                                           float WorldToMeters, FVector& ViewLocation) { // slot 20 (+0xa0)
        if (pass != 1 && pass != 2) return;
        int eye = (pass == 2) ? 1 : 0;

        XrPosef eyePose{{0, 0, 0, 1}, {0, 0, 0}};
        XrVector3f origPos{0, 0, 0};
        float origYaw = 0.0f;
        bool valid = false;

        bool fpMode = g_vrFirstPerson.load(std::memory_order_relaxed);
        bool adsLeftAim = g_vrAdsLeftAim.load(std::memory_order_acquire);
        static float s_fpPrevGameYaw = 0.0f;
        static bool  s_fpHasPrevGameYaw = false;
        static bool  s_adsWasActive = false;
        static bool  s_adsHeadBaseValid = false;
        static XrQuaternionf s_adsHeadBaseOri = {0.0f, 0.0f, 0.0f, 1.0f};
        if (!fpMode || adsLeftAim) {
            s_fpHasPrevGameYaw = false;
        }

        pthread_mutex_lock(&g_viewsMtx);
        if (g_sharedViews.valid) {
            if (eye == 0) {
                // Snapshot both eyes at the start of Left Eye pass so Left & Right share the exact same pose
                g_sharedViews.gameUsedViews[0] = g_sharedViews.views[0];
                g_sharedViews.gameUsedViews[1] = g_sharedViews.views[1];
                g_stereoRenderedThisFrame.store(true, std::memory_order_release);

                const auto& headQ = g_sharedViews.gameUsedViews[0].pose.orientation;
                if (adsLeftAim && !s_adsWasActive) {
                    s_adsHeadBaseOri = headQ;
                    s_adsHeadBaseValid = true;
                    g_sharedViews.adsHeadBaseOri = headQ;
                    g_sharedViews.adsHeadBaseValid = true;
                } else if (!adsLeftAim && s_adsWasActive) {
                    // Align originYaw to current head yaw on exiting ADS so view stays smoothly aimed where you left off!
                    float siny = 2.0f * (headQ.w * headQ.y + headQ.x * headQ.z);
                    float cosy = 1.0f - 2.0f * (headQ.y * headQ.y + headQ.x * headQ.x);
                    g_sharedViews.originYaw = std::atan2(siny, cosy);
                    s_adsHeadBaseValid = false;
                    g_sharedViews.adsHeadBaseValid = false;
                    g_fpHeadYawCompFrames.store(0, std::memory_order_relaxed);
                }
                s_adsWasActive = adsLeftAim;

                if (fpMode) {
                    // 1) Keep HMD horizontal center locked directly on top of the character's neck (0 cm drift)
                    //    every frame while preserving 100% stereo IPD (eye - headCenter) and vertical height (Y).
                    const auto& p0 = g_sharedViews.gameUsedViews[0].pose.position;
                    const auto& p1 = g_sharedViews.gameUsedViews[1].pose.position;
                    g_sharedViews.originPos.x = 0.5f * (p0.x + p1.x);
                    g_sharedViews.originPos.z = 0.5f * (p0.z + p1.z);

                    // 2) Exact originYaw compensation when head-yaw follow rotates UE4 ViewRotation.Yaw
                    //    (skipped during Left-Controller ADS so scope/aim moves freely with the left hand!):
                    if (!adsLeftAim) {
                        float curGameYaw = norm_angle_180(ViewRotation.Yaw);
                        int32_t compFrames = g_fpHeadYawCompFrames.load(std::memory_order_relaxed);
                        if (s_fpHasPrevGameYaw && compFrames > 0) {
                            float deltaGameYaw = norm_angle_180(curGameYaw - s_fpPrevGameYaw);
                            // UE4 +Yaw (right) == OpenXR -Yaw around +Y
                            g_sharedViews.originYaw -= deltaGameYaw * kDegToRad;
                            constexpr float kPi = 3.14159265358979323846f;
                            if (g_sharedViews.originYaw >  kPi) g_sharedViews.originYaw -= 2.0f * kPi;
                            if (g_sharedViews.originYaw < -kPi) g_sharedViews.originYaw += 2.0f * kPi;
                            g_fpHeadYawCompFrames.store(compFrames - 1, std::memory_order_relaxed);
                        }
                        s_fpPrevGameYaw = curGameYaw;
                        s_fpHasPrevGameYaw = true;
                    }
                }
            }
            eyePose = g_sharedViews.gameUsedViews[eye].pose;
            origPos = g_sharedViews.originPos;
            origYaw = g_sharedViews.originYaw;
            valid = true;
            if (eye == 1) {
                // Both Left & Right eyes of this GameThread frame are now finalized: enqueue exact pose
                // into FIFO so RenderThread's xrEndFrame submits THIS exact frame's pose to Quest 3 TimeWarp!
                if (g_sharedViews.qCount >= SharedXrViews::kMaxQueuedFrames) {
                    g_sharedViews.qHead = (g_sharedViews.qHead + 1) % SharedXrViews::kPoseQueueCap;
                    g_sharedViews.qCount--;
                    g_sharedViews.qDropCount++;
                }
                int wIdx = (g_sharedViews.qHead + g_sharedViews.qCount) % SharedXrViews::kPoseQueueCap;
                auto& dst = g_sharedViews.poseQueue[wIdx];
                dst.views[0] = g_sharedViews.gameUsedViews[0];
                dst.views[1] = g_sharedViews.gameUsedViews[1];
                dst.originYaw = g_sharedViews.originYaw;
                dst.gamePitch = norm_angle_180(ViewRotation.Pitch);
                dst.adsBaseValid = g_sharedViews.adsHeadBaseValid;
                dst.adsBaseOri = g_sharedViews.adsHeadBaseOri;
                g_sharedViews.qCount++;
            }
        }
        pthread_mutex_unlock(&g_viewsMtx);

        if (!valid) {
            // Fallback IPD offset if xrLocateViews hasn't produced a pose yet
            float halfIpd = 0.032f * WorldToMeters * (eye == 0 ? -1.0f : 1.0f);
            FQuat camQ = rotator_to_quat(ViewRotation);
            FVector off = quat_rotate(camQ, {0.0f, halfIpd, 0.0f});
            ViewLocation.X += off.X;
            ViewLocation.Y += off.Y;
            ViewLocation.Z += off.Z;
            return;
        }

        // Remove recenter origin position & horizontal yaw in OpenXR space
        float dx = eyePose.position.x - origPos.x;
        float dy = eyePose.position.y - origPos.y;
        float dz = eyePose.position.z - origPos.z;
        float c = std::cos(-origYaw);
        float s = std::sin(-origYaw);
        XrVector3f relXrPos = { dx * c + dz * s, dy, -dx * s + dz * c };

        XrQuaternionf invYawQ = {0.0f, std::sin(-origYaw * 0.5f), 0.0f, std::cos(-origYaw * 0.5f)};
        // Multiply invYawQ * eyePose.orientation in OpenXR right-handed space
        const auto& o = eyePose.orientation;
        XrQuaternionf relXrOri = {
            invYawQ.w * o.x + invYawQ.x * o.w + invYawQ.y * o.z - invYawQ.z * o.y,
            invYawQ.w * o.y - invYawQ.x * o.z + invYawQ.y * o.w + invYawQ.z * o.x,
            invYawQ.w * o.z + invYawQ.x * o.y - invYawQ.y * o.x + invYawQ.z * o.w,
            invYawQ.w * o.w - invYawQ.x * o.x - invYawQ.y * o.y - invYawQ.z * o.z
        };

        FQuat ueEyeQ = openxr_to_ue_quat(relXrOri);
        FVector ueEyePos = openxr_to_ue_pos(relXrPos, WorldToMeters);

        // Record live game & headset angles on every Battle VR frame (used by both 1P head-follow and 1P/3P Left-Controller ADS!)
        if (eye == 0) {
            FRotator hmdRot = quat_to_rotator(ueEyeQ);
            FRotator rawHeadRot = quat_to_rotator(openxr_to_ue_quat(o));
            g_lastRawHeadYaw.store(norm_angle_180(rawHeadRot.Yaw), std::memory_order_relaxed);
            g_fpLastGamePitch.store(norm_angle_180(ViewRotation.Pitch), std::memory_order_relaxed);
            g_fpLastHmdPitch.store(norm_angle_180(hmdRot.Pitch), std::memory_order_relaxed);
            g_fpPitchSampleValid.store(true, std::memory_order_release);
            g_fpLastGameYaw.store(norm_angle_180(ViewRotation.Yaw), std::memory_order_relaxed);
            g_fpLastRelHeadYaw.store(norm_angle_180(hmdRot.Yaw), std::memory_order_relaxed);
            g_fpYawSampleValid.store(true, std::memory_order_release);

            // [FF7FS local preservation] Meta Quest official Comfort Vignette motion tracker (3D VR Battle ONLY).
            // Uses pure UE4 virtual camera ViewLocation/ViewRotation BEFORE adding HMD pose so real head
            // movement never triggers tunneling, while running, falling/high jumps, Chocobo, car, motorcycle,
            // and artificial smooth turning trigger smooth, proportional peripheral FOV comfort reduction.
            static bool   s_vigHasPrev = false;
            static double s_vigPrevTime = 0.0;
            static FVector s_vigPrevLoc = {0.0f, 0.0f, 0.0f};
            static FVector s_vigFiltVel = {0.0f, 0.0f, 0.0f};
            static float  s_vigPrevGameYaw = 0.0f;
            static float  s_vigFiltYawSpd = 0.0f;
            static float  s_vigFiltAcc = 0.0f;
            static float  s_vigCur = 0.0f;
            static float  s_vigHoldTimer = 0.0f;

            struct timespec tsNow{};
            clock_gettime(CLOCK_MONOTONIC, &tsNow);
            double nowSec = static_cast<double>(tsNow.tv_sec) + static_cast<double>(tsNow.tv_nsec) * 1e-9;
            int32_t vigMode = g_vrComfortVignetteMode.load(std::memory_order_relaxed);
            float dt = s_vigHasPrev ? static_cast<float>(nowSec - s_vigPrevTime) : 0.0f;
            float target = 0.0f;

            if (vigMode <= 0 || !s_vigHasPrev || dt <= 0.0005f || dt > 0.25f) {
                if (vigMode <= 0) {
                    s_vigCur = 0.0f;
                    s_vigHoldTimer = 0.0f;
                }
                s_vigFiltVel = {0.0f, 0.0f, 0.0f};
                s_vigFiltYawSpd = 0.0f;
                s_vigFiltAcc = 0.0f;
            } else {
                float w2m = (WorldToMeters > 1.0f) ? WorldToMeters : 100.0f;
                float dxM = (ViewLocation.X - s_vigPrevLoc.X) / w2m;
                float dyM = (ViewLocation.Y - s_vigPrevLoc.Y) / w2m;
                float dzM = (ViewLocation.Z - s_vigPrevLoc.Z) / w2m;
                float distM = std::sqrt(dxM * dxM + dyM * dyM + dzM * dzM);

                // Ignore teleport / respawn / camera-cut discontinuities (> 4 m in a single frame)
                if (distM < 4.0f) {
                    FVector rawVel = { dxM / dt, dyM / dt, dzM / dt };
                    constexpr float kVelAlpha = 0.35f;
                    FVector prevVel = s_vigFiltVel;
                    s_vigFiltVel.X += (rawVel.X - s_vigFiltVel.X) * kVelAlpha;
                    s_vigFiltVel.Y += (rawVel.Y - s_vigFiltVel.Y) * kVelAlpha;
                    s_vigFiltVel.Z += (rawVel.Z - s_vigFiltVel.Z) * kVelAlpha;

                    float vHoriz = std::sqrt(s_vigFiltVel.X * s_vigFiltVel.X + s_vigFiltVel.Y * s_vigFiltVel.Y);
                    float vVert  = std::fabs(s_vigFiltVel.Z);

                    float ax = (s_vigFiltVel.X - prevVel.X) / dt;
                    float ay = (s_vigFiltVel.Y - prevVel.Y) / dt;
                    float az = (s_vigFiltVel.Z - prevVel.Z) / dt;
                    float rawAcc = std::sqrt(ax * ax + ay * ay + az * az);
                    s_vigFiltAcc += (rawAcc - s_vigFiltAcc) * 0.25f;

                    // Artificial virtual yaw speed (skip 1P physical head-follow compensation and ADS scope aim)
                    bool isPhysicalFollow = (fpMode && g_fpHeadYawCompFrames.load(std::memory_order_relaxed) > 0) || adsLeftAim;
                    float rawYawSpd = isPhysicalFollow ? 0.0f
                                                       : (std::fabs(norm_angle_180(ViewRotation.Yaw - s_vigPrevGameYaw)) / dt);
                    if (rawYawSpd > 600.0f) rawYawSpd = 0.0f;
                    s_vigFiltYawSpd += (rawYawSpd - s_vigFiltYawSpd) * 0.35f;

                    auto ramp = [](float val, float lo, float hi) -> float {
                        if (val <= lo) return 0.0f;
                        if (val >= hi) return 1.0f;
                        return (val - lo) / (hi - lo);
                    };

                    // 1) Horizontal locomotion (calibrated to FF7FS UE4 speeds):
                    //    standing/slow walk (<1.8 m/s)=0, running/sprint (1.8..5.5 m/s)->0.55,
                    //    Chocobo/car/motorcycle/helicopter (5.5..16.0 m/s)->0.88
                    float linearScore = 0.0f;
                    if (vHoriz > 1.8f) {
                        if (vHoriz <= 5.5f) {
                            linearScore = 0.55f * ramp(vHoriz, 1.8f, 5.5f);
                        } else {
                            linearScore = 0.55f + 0.33f * ramp(vHoriz, 5.5f, 16.0f);
                        }
                    }
                    // 2) Vertical falls / high jumps / skydiving (strongest vestibular vection trigger)
                    float vertScore = ramp(vVert, 2.2f, 10.0f);
                    // 3) Linear acceleration / braking / dodge / grapple launch
                    float accelScore = 0.70f * ramp(s_vigFiltAcc, 10.0f, 30.0f);
                    // 4) Artificial smooth turning (Right Stick / vehicle steering)
                    float turnScore = 0.72f * ramp(s_vigFiltYawSpd, 25.0f, 120.0f);

                    target = std::max(std::max(linearScore, vertScore), std::max(accelScore, turnScore));
                    float modeScale = (vigMode == 1) ? 0.70f : ((vigMode >= 3) ? 1.15f : 1.0f);
                    target = std::min(1.0f, target * modeScale);
                }
            }

            if (vigMode > 0 && dt > 0.0005f && dt <= 0.25f) {
                // Meta official asymmetric envelope: fast smooth ease-in (~0.14s), brief hold (0.12s), gentle ease-out (~0.28s)
                if (target > s_vigCur) {
                    s_vigHoldTimer = 0.12f;
                    float kIn = 1.0f - std::exp(-dt / 0.14f);
                    s_vigCur += (target - s_vigCur) * kIn;
                } else {
                    if (s_vigHoldTimer > 0.0f) {
                        s_vigHoldTimer -= dt;
                    } else {
                        float kOut = 1.0f - std::exp(-dt / 0.28f);
                        s_vigCur += (target - s_vigCur) * kOut;
                        if (s_vigCur < 0.003f) s_vigCur = 0.0f;
                    }
                }
            }
            g_vrVignetteIntensity.store(s_vigCur, std::memory_order_relaxed);
            s_vigPrevTime = nowSec;
            s_vigPrevLoc = ViewLocation;
            s_vigPrevGameYaw = ViewRotation.Yaw;
            s_vigHasPrev = true;
        }

        FQuat camQ;
        if (adsLeftAim && s_adsHeadBaseValid) {
            // Left-Controller ADS Scope Aim: camera follows full gun ViewRotation (both Pitch & Yaw steered by
            // the left Touch Plus controller!), plus subtle 6DoF head micro-motion relative to ADS entry pose
            // so there is zero double-pitch/double-yaw and zero frozen-screen nausea.
            camQ = rotator_to_quat(ViewRotation);
            const auto& b = s_adsHeadBaseOri;
            XrQuaternionf ib = {-b.x, -b.y, -b.z, b.w};
            XrQuaternionf deltaXr = {
                ib.w * o.x + ib.x * o.w + ib.y * o.z - ib.z * o.y,
                ib.w * o.y - ib.x * o.z + ib.y * o.w + ib.z * o.x,
                ib.w * o.z + ib.x * o.y - ib.y * o.x + ib.z * o.w,
                ib.w * o.w - ib.x * o.x - ib.y * o.y - ib.z * o.z
            };
            ueEyeQ = openxr_to_ue_quat(deltaXr);
        } else if (fpMode) {
            // Industry-standard VR FPS: horizon-locked base (Yaw only, Pitch=0, Roll=0) so head tracking
            // never introduces horizon tilt/Dutch-angle nausea.
            camQ = rotator_to_quat({0.0f, ViewRotation.Yaw, 0.0f});
            // Place eyes at anatomical head position relative to C_Neck_a (+8 cm forward, +8 cm up)
            // when not aiming down native ADS sights!
            if (!g_vrAdsHeld.load(std::memory_order_relaxed)) {
                FVector fpEyeOff = quat_rotate(camQ, {8.0f, 0.0f, 8.0f});
                ViewLocation.X += fpEyeOff.X;
                ViewLocation.Y += fpEyeOff.Y;
                ViewLocation.Z += fpEyeOff.Z;
            }
        } else {
            // 3rd-person VR: keep full game camera rotation (Right Stick orbit + 6DoF head look)
            camQ = rotator_to_quat(ViewRotation);
        }

        FQuat finalQ = quat_mul(camQ, ueEyeQ);
        FVector worldEyeOffset = quat_rotate(camQ, ueEyePos);

        ViewLocation.X += worldEyeOffset.X;
        ViewLocation.Y += worldEyeOffset.Y;
        ViewLocation.Z += worldEyeOffset.Z;
        ViewRotation = quat_to_rotator(finalQ);
    }

    virtual FMatrix GetStereoProjectionMatrix(int32_t pass) const {               // slot 21 (+0xa8)
        int eye = (pass == 2) ? 1 : 0;
        XrFovf fov{-0.85f, 0.85f, 0.85f, -0.85f};
        pthread_mutex_lock(&g_viewsMtx);
        if (g_sharedViews.valid) {
            fov = g_sharedViews.gameUsedViews[eye].fov;
        }
        pthread_mutex_unlock(&g_viewsMtx);

        float tanL = std::tan(fov.angleLeft);
        float tanR = std::tan(fov.angleRight);
        float tanU = std::tan(fov.angleUp);
        float tanD = std::tan(fov.angleDown);
        float sumRL = tanR + tanL;
        float sumUD = tanU + tanD;
        float invRL = 1.0f / (tanR - tanL);
        float invUD = 1.0f / (tanU - tanD);
        // Tighter 5 cm near plane in First-Person VR so hands, forearms & gun stock never clip up close!
        float zNear = g_vrFirstPerson.load(std::memory_order_relaxed) ? 5.0f : 10.0f;

        FMatrix m{};
        m.M[0][0] = 2.0f * invRL;
        m.M[1][1] = 2.0f * invUD;
        m.M[2][0] = -sumRL * invRL;
        m.M[2][1] = -sumUD * invUD;
        m.M[2][3] = 1.0f;
        m.M[3][2] = zNear;
        return m;
    }

    virtual void InitCanvasFromView(void* InView, void* Canvas) {                 // slot 22 (+0xb0)
        if (InView && Canvas) {
            std::memcpy(static_cast<uint8_t*>(Canvas) + 0x270,
                        static_cast<const uint8_t*>(InView) + 0x3c0, 64);
        }
    }
    virtual void RenderTexture_RenderThread(void* /*RHICmdList*/, void* /*BackBuffer*/,
                                            void* SrcTexture, FVector2D /*WindowSize*/) { // slot 23 (+0xb8)
        if (!SrcTexture) return;

        // Pure CPU reads only! UE4 may call RenderTexture_RenderThread on RenderThread while
        // the EGL/GLES context lives on RHIThread, so all GL calls happen in hook_eglSwapBuffers.
        // Verified FOpenGLTexture2D layout (vtable 0x077a2cd0):
        //   slot +0x40 (vtbl[8]): GetNativeResource() -> returns &FOpenGLTextureBase::Resource (GLuint*)
        //   +0x58: uint32 SizeX, +0x5c: uint32 SizeY
        using FnGetNativeRes = void* (*)(void*);
        void** vtbl = *reinterpret_cast<void***>(SrcTexture);
        GLuint texId = 0;
        if (vtbl && vtbl[8]) {
            auto* resPtr = reinterpret_cast<GLuint*>(reinterpret_cast<FnGetNativeRes>(vtbl[8])(SrcTexture));
            if (resPtr) texId = *resPtr;
        }
        uint32_t texW = *reinterpret_cast<const uint32_t*>(static_cast<const uint8_t*>(SrcTexture) + 0x58);
        uint32_t texH = *reinterpret_cast<const uint32_t*>(static_cast<const uint8_t*>(SrcTexture) + 0x5c);

        if (texId != 0) {
            g_stereoSceneTex.store(texId, std::memory_order_release);
            g_stereoSceneW.store(static_cast<int32_t>(texW), std::memory_order_relaxed);
            g_stereoSceneH.store(static_cast<int32_t>(texH), std::memory_order_relaxed);
            g_stereoSceneSeq.fetch_add(1, std::memory_order_release);
        }
    }
    virtual void* GetRenderTargetManager() { return &g_rtManager; }               // slot 24 (+0xc0)
    virtual void* GetStereoLayers() { return nullptr; }                           // slot 25 (+0xc8)
    virtual void SetupViewFamily(void*, int32_t) {}                               // slot 26 (+0xd0)
    virtual bool GetStereoPostProcessSettings(void*, int32_t, float&) { return false; } // slot 27 (+0xd8)
    virtual void OnLateUpdateApplied(void*, int32_t) {}                           // slot 28 (+0xe0)
};

FF7FSStereoDevice g_stereoDevice;

std::atomic<bool> g_stereoInjected{false};

void force_native_mobile_scale() {
    if (!g_ue4Base) return;
    // 1. r.MobileContentScaleFactor = 0.0 -> native full resolution (3200x1440)
    auto* dataPtr = *reinterpret_cast<float* volatile*>(g_ue4Base + kRvaMobileContentScaleVar + 0x10);
    if (dataPtr) {
        if (dataPtr[0] != 0.0f || dataPtr[1] != 0.0f) {
            LOGI("Forcing r.MobileContentScaleFactor %.2f -> 0.0 (native %dx%d)",
                 dataPtr[0], kTargetWidth, kTargetHeight);
            dataPtr[0] = 0.0f;
            dataPtr[1] = 0.0f;
        }
    }
    // 2. Slate.DrawToVRRenderTarget = 0.0 -> keep 2D Slate menus/HUD off the 3D Stereo VR render target
    //    so FSlateRHIRenderer invokes RenderTexture_RenderThread and draws 2D UI purely to BackBuffer!
    auto* slateVrPtr = *reinterpret_cast<float* volatile*>(g_ue4Base + kRvaSlateDrawToVrRtVar + 0x10);
    if (slateVrPtr) {
        if (slateVrPtr[0] != 0.0f || slateVrPtr[1] != 0.0f) {
            LOGI("Forcing Slate.DrawToVRRenderTarget %.2f -> 0.0 (dual-layer 2D UI over 3D VR)",
                 slateVrPtr[0]);
            slateVrPtr[0] = 0.0f;
            slateVrPtr[1] = 0.0f;
        }
    }
}

void try_inject_stereo_device() {
    force_native_mobile_scale();
    if (g_stereoInjected.load(std::memory_order_acquire) || !g_ue4Base) return;
    void* engine = *reinterpret_cast<void* volatile*>(g_ue4Base + kRvaGEngine);
    if (!engine) return;

    auto* slotObj = reinterpret_cast<void**>(static_cast<uint8_t*>(engine) + kOffEngineStereoDevice);
    auto* slotRef = reinterpret_cast<void**>(static_cast<uint8_t*>(engine) + kOffEngineStereoDevice + 8);
    if (*slotObj == nullptr) {
        *slotRef = &g_fakeRefCtrl;
        *slotObj = &g_stereoDevice;
        g_stereoInjected.store(true, std::memory_order_release);
        LOGI("Injected FF7FSStereoDevice=%p into GEngine=%p (+0xaf0)!", &g_stereoDevice, engine);
    } else {
        g_stereoInjected.store(true, std::memory_order_release);
    }
}

void* early_engine_watcher(void*) {
    // Poll GEngine every 500us during boot so FF7FSStereoDevice is plugged in BEFORE
    // ULocalPlayer::PostInitProperties() runs and allocates its ViewStates array!
    for (int i = 0; i < 40000 && !g_stereoInjected.load(std::memory_order_acquire); ++i) {
        try_inject_stereo_device();
        if (g_stereoInjected.load(std::memory_order_acquire)) break;
        usleep(500);
    }
    return nullptr;
}

// ---------------------------------------------------------------------------
// Helpers: locate libUE4.so and patch .got.plt
// ---------------------------------------------------------------------------

int find_ue4_cb(struct dl_phdr_info* info, size_t, void* data) {
    if (info->dlpi_name && std::strstr(info->dlpi_name, "libUE4.so")) {
        *reinterpret_cast<uintptr_t*>(data) = static_cast<uintptr_t>(info->dlpi_addr);
        return 1;
    }
    return 0;
}

uintptr_t find_ue4_base() {
    uintptr_t base = 0;
    dl_iterate_phdr(find_ue4_cb, &base);
    return base;
}

template <typename Fn>
bool patch_got(uintptr_t rva, Fn replacement, Fn* out_orig) {
    if (!g_ue4Base) return false;
    uintptr_t addr = g_ue4Base + rva;
    long page_size = sysconf(_SC_PAGESIZE);
    uintptr_t page = addr & ~(static_cast<uintptr_t>(page_size) - 1);
    if (mprotect(reinterpret_cast<void*>(page), static_cast<size_t>(page_size),
                 PROT_READ | PROT_WRITE) != 0) {
        LOGE("mprotect RW failed for GOT 0x%lx", static_cast<unsigned long>(rva));
        return false;
    }
    auto* slot = reinterpret_cast<void**>(addr);
    if (out_orig && *out_orig == nullptr) {
        *out_orig = reinterpret_cast<Fn>(*slot);
    }
    *slot = reinterpret_cast<void*>(replacement);
    __builtin___clear_cache(reinterpret_cast<char*>(addr), reinterpret_cast<char*>(addr + sizeof(void*)));
    return true;
}

// ---------------------------------------------------------------------------
// GLES capture FBO
// ---------------------------------------------------------------------------

bool is_ue4_render_thread() {
    return g_hasRenderThread && pthread_equal(pthread_self(), g_renderThread);
}

void ensure_capture_fbo() {
    if (g_captureFbo != 0) return;
    if (eglGetCurrentContext() == EGL_NO_CONTEXT) return;

    t_inOxrBlit = true;
    GLint prevTex = 0, prevRbo = 0, prevDrawFb = 0, prevReadFb = 0;
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &prevTex);
    glGetIntegerv(GL_RENDERBUFFER_BINDING, &prevRbo);
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &prevDrawFb);
    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &prevReadFb);

    glGenTextures(1, &g_captureColor);
    glBindTexture(GL_TEXTURE_2D, g_captureColor);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, g_capW, g_capH, 0, GL_RGBA, GL_UNSIGNED_BYTE, nullptr);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);

    glGenRenderbuffers(1, &g_captureDepth);
    glBindRenderbuffer(GL_RENDERBUFFER, g_captureDepth);
    glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH24_STENCIL8, g_capW, g_capH);

    glGenFramebuffers(1, &g_captureFbo);
    g_origGlBindFramebuffer(GL_FRAMEBUFFER, g_captureFbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, g_captureColor, 0);
    glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_STENCIL_ATTACHMENT, GL_RENDERBUFFER, g_captureDepth);
    GLenum status = glCheckFramebufferStatus(GL_FRAMEBUFFER);
    LOGI("Created capture FBO=%u (%dx%d) status=0x%x", g_captureFbo, g_capW, g_capH, status);

    glBindTexture(GL_TEXTURE_2D, static_cast<GLuint>(prevTex));
    glBindRenderbuffer(GL_RENDERBUFFER, static_cast<GLuint>(prevRbo));
    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, static_cast<GLuint>(prevDrawFb));
    g_origGlBindFramebuffer(GL_READ_FRAMEBUFFER, static_cast<GLuint>(prevReadFb));
    t_inOxrBlit = false;
}

// ---------------------------------------------------------------------------
// OpenXR setup & swapchain helpers
// ---------------------------------------------------------------------------

#define XR_CHECK(call, msg)                                                   \
    do {                                                                      \
        XrResult _res = (call);                                               \
        if (XR_FAILED(_res)) {                                                \
            LOGE("%s failed: XrResult=%d", (msg), static_cast<int>(_res));    \
            return false;                                                     \
        }                                                                     \
    } while (0)

void destroy_swapchain_set(OxrSwapchainSet& s) {
    if (!s.fbos.empty()) {
        glDeleteFramebuffers(static_cast<GLsizei>(s.fbos.size()), s.fbos.data());
        s.fbos.clear();
    }
    s.images.clear();
    if (s.handle != XR_NULL_HANDLE) {
        xrDestroySwapchain(s.handle);
        s.handle = XR_NULL_HANDLE;
    }
    s.width = 0;
    s.height = 0;
}

bool create_swapchain_set(int32_t w, int32_t h, OxrSwapchainSet& out) {
    out.width = w;
    out.height = h;

    XrSwapchainCreateInfo swci{XR_TYPE_SWAPCHAIN_CREATE_INFO};
    swci.usageFlags = XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT |
                      XR_SWAPCHAIN_USAGE_SAMPLED_BIT |
                      XR_SWAPCHAIN_USAGE_TRANSFER_DST_BIT;
    swci.format = g_oxr.swapFormat;
    swci.sampleCount = 1;
    swci.width = static_cast<uint32_t>(w);
    swci.height = static_cast<uint32_t>(h);
    swci.faceCount = 1;
    swci.arraySize = 1;
    swci.mipCount = 1;
    XR_CHECK(xrCreateSwapchain(g_oxr.session, &swci, &out.handle), "xrCreateSwapchain");

    uint32_t imgCount = 0;
    xrEnumerateSwapchainImages(out.handle, 0, &imgCount, nullptr);
    out.images.assign(imgCount, {XR_TYPE_SWAPCHAIN_IMAGE_OPENGL_ES_KHR});
    XR_CHECK(xrEnumerateSwapchainImages(out.handle, imgCount, &imgCount,
                                        reinterpret_cast<XrSwapchainImageBaseHeader*>(out.images.data())),
             "xrEnumerateSwapchainImages");

    t_inOxrBlit = true;
    GLint prevDrawFb = 0;
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &prevDrawFb);
    out.fbos.resize(imgCount, 0);
    glGenFramebuffers(static_cast<GLsizei>(imgCount), out.fbos.data());
    for (uint32_t i = 0; i < imgCount; ++i) {
        g_origGlBindFramebuffer(GL_FRAMEBUFFER, out.fbos[i]);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, out.images[i].image, 0);
    }
    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, static_cast<GLuint>(prevDrawFb));
    t_inOxrBlit = false;
    return true;
}

// [FF7FS local preservation] Value of a settings.ini [VR] key (last one wins); false if absent.
// files/ff7fs_settings.ini is the same file UserSettings.lua reads.
bool read_vr_setting(const char* key, char* out, size_t outSize) {
    FILE* f = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/ff7fs_settings.ini", "r");
    if (!f) return false;
    bool found = false;
    bool inVr = false;
    const size_t keyLen = std::strlen(key);
    char line[512];
    while (std::fgets(line, sizeof(line), f)) {
        char* s = line;
        while (*s == ' ' || *s == '\t') ++s;
        char* end = s + std::strlen(s);
        while (end > s && (end[-1] == '\n' || end[-1] == '\r' || end[-1] == ' ' || end[-1] == '\t')) *--end = '\0';
        if (*s == '#' || *s == ';' || *s == '\0') continue;
        if (*s == '[') {
            inVr = (strncasecmp(s, "[VR]", 4) == 0);
            continue;
        }
        if (!inVr) continue;
        char* eq = std::strchr(s, '=');
        if (!eq) continue;
        char* keyEnd = eq;
        while (keyEnd > s && (keyEnd[-1] == ' ' || keyEnd[-1] == '\t')) --keyEnd;
        if (static_cast<size_t>(keyEnd - s) != keyLen || strncasecmp(s, key, keyLen) != 0) continue;
        char* v = eq + 1;
        while (*v == ' ' || *v == '\t') ++v;
        char* cut = std::strpbrk(v, " \t#;");
        if (cut) *cut = '\0';
        std::snprintf(out, outSize, "%s", v);
        found = true;
    }
    std::fclose(f);
    return found;
}

// Boolean [VR] key (true / false / on / off / 1 / 0).
bool read_vr_bool_setting(const char* key, bool defaultValue) {
    char v[64];
    if (!read_vr_setting(key, v, sizeof(v))) return defaultValue;
    if (strcasecmp(v, "false") == 0 || strcasecmp(v, "off") == 0 || std::strcmp(v, "0") == 0) return false;
    if (strcasecmp(v, "true") == 0 || strcasecmp(v, "on") == 0 || std::strcmp(v, "1") == 0) return true;
    return defaultValue;
}

// Integer [VR] key clamped to [lo, hi].
long read_vr_int_setting(const char* key, long defaultValue, long lo, long hi) {
    char v[64];
    if (!read_vr_setting(key, v, sizeof(v))) return defaultValue;
    char* end = nullptr;
    long n = std::strtol(v, &end, 10);
    if (end == v) return defaultValue;
    return std::max(lo, std::min(hi, n));
}

bool create_action(XrActionSet set, XrActionType type, const char* name,
                   const char* loc, XrAction* out) {
    XrActionCreateInfo ci{XR_TYPE_ACTION_CREATE_INFO};
    ci.actionType = type;
    std::strncpy(ci.actionName, name, sizeof(ci.actionName) - 1);
    std::strncpy(ci.localizedActionName, loc, sizeof(ci.localizedActionName) - 1);
    XR_CHECK(xrCreateAction(set, &ci, out), name);
    return true;
}

XrPath xr_path(const char* str) {
    XrPath p = XR_NULL_PATH;
    xrStringToPath(g_oxr.instance, str, &p);
    return p;
}

bool init_openxr_actions() {
    XrActionSetCreateInfo asci{XR_TYPE_ACTION_SET_CREATE_INFO};
    std::strncpy(asci.actionSetName, "ff7fs_gamepad", sizeof(asci.actionSetName) - 1);
    std::strncpy(asci.localizedActionSetName, "FF7FS Gamepad", sizeof(asci.localizedActionSetName) - 1);
    asci.priority = 0;
    XR_CHECK(xrCreateActionSet(g_oxr.instance, &asci, &g_oxr.actionSet), "xrCreateActionSet");

    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_VECTOR2F_INPUT, "left_stick",    "Left Stick",    &g_oxr.actLeftStick))    return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_VECTOR2F_INPUT, "right_stick",   "Right Stick",   &g_oxr.actRightStick))   return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_FLOAT_INPUT,    "left_trigger",  "Left Trigger",  &g_oxr.actLeftTrigger))  return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_FLOAT_INPUT,    "right_trigger", "Right Trigger", &g_oxr.actRightTrigger)) return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_FLOAT_INPUT,    "left_grip",     "Left Grip",     &g_oxr.actLeftGrip))     return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_FLOAT_INPUT,    "right_grip",    "Right Grip",    &g_oxr.actRightGrip))    return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_BOOLEAN_INPUT,  "btn_a",         "Button A",      &g_oxr.actBtnA))         return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_BOOLEAN_INPUT,  "btn_b",         "Button B",      &g_oxr.actBtnB))         return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_BOOLEAN_INPUT,  "btn_x",         "Button X",      &g_oxr.actBtnX))         return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_BOOLEAN_INPUT,  "btn_y",         "Button Y",      &g_oxr.actBtnY))         return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_BOOLEAN_INPUT,  "btn_l3",        "Left Stick Click",  &g_oxr.actBtnL3))    return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_BOOLEAN_INPUT,  "btn_r3",        "Right Stick Click", &g_oxr.actBtnR3))    return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_BOOLEAN_INPUT,  "btn_menu",      "Menu",          &g_oxr.actBtnMenu))      return false;
    if (!create_action(g_oxr.actionSet, XR_ACTION_TYPE_POSE_INPUT,     "right_aim_pose", "Right Aim Pose", &g_oxr.actRightAimPose)) return false;

    std::vector<XrActionSuggestedBinding> bindings = {
        {g_oxr.actLeftStick,    xr_path("/user/hand/left/input/thumbstick")},
        {g_oxr.actRightStick,   xr_path("/user/hand/right/input/thumbstick")},
        {g_oxr.actLeftTrigger,  xr_path("/user/hand/left/input/trigger/value")},
        {g_oxr.actRightTrigger, xr_path("/user/hand/right/input/trigger/value")},
        {g_oxr.actLeftGrip,     xr_path("/user/hand/left/input/squeeze/value")},
        {g_oxr.actRightGrip,    xr_path("/user/hand/right/input/squeeze/value")},
        {g_oxr.actBtnA,         xr_path("/user/hand/right/input/a/click")},
        {g_oxr.actBtnB,         xr_path("/user/hand/right/input/b/click")},
        {g_oxr.actBtnX,         xr_path("/user/hand/left/input/x/click")},
        {g_oxr.actBtnY,         xr_path("/user/hand/left/input/y/click")},
        {g_oxr.actBtnL3,        xr_path("/user/hand/left/input/thumbstick/click")},
        {g_oxr.actBtnR3,        xr_path("/user/hand/right/input/thumbstick/click")},
        {g_oxr.actBtnMenu,      xr_path("/user/hand/left/input/menu/click")},
        {g_oxr.actRightAimPose, xr_path("/user/hand/right/input/aim/pose")},
    };

    XrInteractionProfileSuggestedBinding suggested{XR_TYPE_INTERACTION_PROFILE_SUGGESTED_BINDING};
    suggested.interactionProfile = xr_path("/interaction_profiles/oculus/touch_controller");
    suggested.suggestedBindings = bindings.data();
    suggested.countSuggestedBindings = static_cast<uint32_t>(bindings.size());
    XR_CHECK(xrSuggestInteractionProfileBindings(g_oxr.instance, &suggested), "xrSuggestInteractionProfileBindings");

    XrSessionActionSetsAttachInfo attach{XR_TYPE_SESSION_ACTION_SETS_ATTACH_INFO};
    attach.countActionSets = 1;
    attach.actionSets = &g_oxr.actionSet;
    XR_CHECK(xrAttachSessionActionSets(g_oxr.session, &attach), "xrAttachSessionActionSets");

    XrActionSpaceCreateInfo asciPose{XR_TYPE_ACTION_SPACE_CREATE_INFO};
    asciPose.action = g_oxr.actRightAimPose;
    asciPose.poseInActionSpace = {{0.0f, 0.0f, 0.0f, 1.0f}, {0.0f, 0.0f, 0.0f}};
    if (XR_FAILED(xrCreateActionSpace(g_oxr.session, &asciPose, &g_oxr.rightAimSpace))) {
        LOGW("xrCreateActionSpace(right_aim_pose) failed; right-controller ADS aim disabled");
        g_oxr.rightAimSpace = XR_NULL_HANDLE;
    }
    LOGI("OpenXR Touch Plus actions attached (%zu bindings, rightAimSpace=%p)",
         bindings.size(), reinterpret_cast<void*>(g_oxr.rightAimSpace));
    return true;
}

bool init_openxr(EGLDisplay dpy, EGLContext ctx) {
    if (g_oxr.initialized) return true;
    if (g_oxr.failed) return false;
    if (!g_vm || !g_activity) return false;

    // Resolve glCopyImageSubData (core GLES 3.2 / EXT_copy_image) for bit-exact sRGB transfer
    g_pfnCopyImageSubData = reinterpret_cast<FnGlCopyImageSubData>(g_origEglGetProcAddress("glCopyImageSubData"));
    if (!g_pfnCopyImageSubData) {
        g_pfnCopyImageSubData = reinterpret_cast<FnGlCopyImageSubData>(g_origEglGetProcAddress("glCopyImageSubDataEXT"));
    }
    LOGI("Initializing OpenXR (dpy=%p ctx=%p copyImageSubData=%p)...", dpy, ctx, g_pfnCopyImageSubData);

    PFN_xrInitializeLoaderKHR pfnInitLoader = nullptr;
    if (XR_SUCCEEDED(xrGetInstanceProcAddr(XR_NULL_HANDLE, "xrInitializeLoaderKHR",
                                           reinterpret_cast<PFN_xrVoidFunction*>(&pfnInitLoader))) &&
        pfnInitLoader != nullptr) {
        XrLoaderInitInfoAndroidKHR loaderInfo{XR_TYPE_LOADER_INIT_INFO_ANDROID_KHR};
        loaderInfo.applicationVM = g_vm;
        loaderInfo.applicationContext = g_activity;
        pfnInitLoader(reinterpret_cast<const XrLoaderInitInfoBaseHeaderKHR*>(&loaderInfo));
    }

    // Enable XR_FB_display_refresh_rate & XR_EXT_performance_settings if supported by Quest 3 runtime
    bool hasRefreshRateExt = false;
    bool hasPerfSettingsExt = false;
    bool hasSecureContentExt = false;
    uint32_t extCount = 0;
    if (XR_SUCCEEDED(xrEnumerateInstanceExtensionProperties(nullptr, 0, &extCount, nullptr)) && extCount > 0) {
        std::vector<XrExtensionProperties> availExts(extCount, {XR_TYPE_EXTENSION_PROPERTIES});
        if (XR_SUCCEEDED(xrEnumerateInstanceExtensionProperties(nullptr, extCount, &extCount, availExts.data()))) {
            for (const auto& ep : availExts) {
                if (std::strcmp(ep.extensionName, XR_FB_DISPLAY_REFRESH_RATE_EXTENSION_NAME) == 0) {
                    hasRefreshRateExt = true;
                } else if (std::strcmp(ep.extensionName, XR_EXT_PERFORMANCE_SETTINGS_EXTENSION_NAME) == 0) {
                    hasPerfSettingsExt = true;
                } else if (std::strcmp(ep.extensionName, XR_FB_COMPOSITION_LAYER_SECURE_CONTENT_EXTENSION_NAME) == 0) {
                    hasSecureContentExt = true;
                }
            }
        }
    }
    bool hideVignetteInRecordings = read_vr_bool_setting("hide_vignette_in_recordings", true);
    g_oxr.vignetteLayerEnabled = hasSecureContentExt && hideVignetteInRecordings;
    LOGI("Comfort vignette capture exclusion: setting=%d secureContentExt=%d -> separate excluded layer=%d",
         hideVignetteInRecordings ? 1 : 0, hasSecureContentExt ? 1 : 0, g_oxr.vignetteLayerEnabled ? 1 : 0);

    std::vector<const char*> exts = {
        XR_KHR_ANDROID_CREATE_INSTANCE_EXTENSION_NAME,
        XR_KHR_OPENGL_ES_ENABLE_EXTENSION_NAME,
    };
    if (hasRefreshRateExt) {
        exts.push_back(XR_FB_DISPLAY_REFRESH_RATE_EXTENSION_NAME);
    }
    if (hasPerfSettingsExt) {
        exts.push_back(XR_EXT_PERFORMANCE_SETTINGS_EXTENSION_NAME);
    }
    if (g_oxr.vignetteLayerEnabled) {
        exts.push_back(XR_FB_COMPOSITION_LAYER_SECURE_CONTENT_EXTENSION_NAME);
    }

    XrInstanceCreateInfoAndroidKHR androidCreateInfo{XR_TYPE_INSTANCE_CREATE_INFO_ANDROID_KHR};
    androidCreateInfo.applicationVM = g_vm;
    androidCreateInfo.applicationActivity = g_activity;

    XrInstanceCreateInfo ici{XR_TYPE_INSTANCE_CREATE_INFO};
    ici.next = &androidCreateInfo;
    std::strncpy(ici.applicationInfo.applicationName, "FF7FS_VR", XR_MAX_APPLICATION_NAME_SIZE - 1);
    ici.applicationInfo.applicationVersion = 2;
    std::strncpy(ici.applicationInfo.engineName, "UE4.25", XR_MAX_ENGINE_NAME_SIZE - 1);
    ici.applicationInfo.engineVersion = 425;
    ici.applicationInfo.apiVersion = XR_API_VERSION_1_0;
    ici.enabledExtensionCount = static_cast<uint32_t>(exts.size());
    ici.enabledExtensionNames = exts.data();

    if (XR_FAILED(xrCreateInstance(&ici, &g_oxr.instance))) {
        LOGE("xrCreateInstance failed");
        g_oxr.failed = true;
        return false;
    }

    XrSystemGetInfo sgi{XR_TYPE_SYSTEM_GET_INFO};
    sgi.formFactor = XR_FORM_FACTOR_HEAD_MOUNTED_DISPLAY;
    if (XR_FAILED(xrGetSystem(g_oxr.instance, &sgi, &g_oxr.systemId))) {
        LOGE("xrGetSystem failed");
        g_oxr.failed = true;
        return false;
    }

    PFN_xrGetOpenGLESGraphicsRequirementsKHR pfnGetReqs = nullptr;
    XR_CHECK(xrGetInstanceProcAddr(g_oxr.instance, "xrGetOpenGLESGraphicsRequirementsKHR",
                                   reinterpret_cast<PFN_xrVoidFunction*>(&pfnGetReqs)),
             "xrGetInstanceProcAddr(xrGetOpenGLESGraphicsRequirementsKHR)");
    XrGraphicsRequirementsOpenGLESKHR reqs{XR_TYPE_GRAPHICS_REQUIREMENTS_OPENGL_ES_KHR};
    XR_CHECK(pfnGetReqs(g_oxr.instance, g_oxr.systemId, &reqs), "xrGetOpenGLESGraphicsRequirementsKHR");

    EGLint cfgId = 0;
    eglQueryContext(dpy, ctx, EGL_CONFIG_ID, &cfgId);
    EGLConfig cfg = nullptr;
    EGLint numCfg = 0;
    EGLint attrs[] = {EGL_CONFIG_ID, cfgId, EGL_NONE};
    eglChooseConfig(dpy, attrs, &cfg, 1, &numCfg);

    XrGraphicsBindingOpenGLESAndroidKHR gfxBinding{XR_TYPE_GRAPHICS_BINDING_OPENGL_ES_ANDROID_KHR};
    gfxBinding.display = dpy;
    gfxBinding.config  = cfg;
    gfxBinding.context = ctx;

    XrSessionCreateInfo sci{XR_TYPE_SESSION_CREATE_INFO};
    sci.next = &gfxBinding;
    sci.systemId = g_oxr.systemId;
    if (XR_FAILED(xrCreateSession(g_oxr.instance, &sci, &g_oxr.session))) {
        LOGE("xrCreateSession failed");
        g_oxr.failed = true;
        return false;
    }

    if (hasRefreshRateExt) {
        PFN_xrRequestDisplayRefreshRateFB pfnReqRate = nullptr;
        if (XR_SUCCEEDED(xrGetInstanceProcAddr(g_oxr.instance, "xrRequestDisplayRefreshRateFB",
                                               reinterpret_cast<PFN_xrVoidFunction*>(&pfnReqRate))) &&
            pfnReqRate != nullptr) {
            XrResult rr = pfnReqRate(g_oxr.session, 72.0f);
            LOGI("xrRequestDisplayRefreshRateFB(72.0 Hz) -> XrResult=%d", static_cast<int>(rr));
        }
    }

    if (hasPerfSettingsExt) {
        PFN_xrPerfSettingsSetPerformanceLevelEXT pfnPerf = nullptr;
        if (XR_SUCCEEDED(xrGetInstanceProcAddr(g_oxr.instance, "xrPerfSettingsSetPerformanceLevelEXT",
                                               reinterpret_cast<PFN_xrVoidFunction*>(&pfnPerf))) &&
            pfnPerf != nullptr) {
            XrResult rCpu = pfnPerf(g_oxr.session, XR_PERF_SETTINGS_DOMAIN_CPU_EXT, XR_PERF_SETTINGS_LEVEL_BOOST_EXT);
            XrResult rGpu = pfnPerf(g_oxr.session, XR_PERF_SETTINGS_DOMAIN_GPU_EXT, XR_PERF_SETTINGS_LEVEL_BOOST_EXT);
            LOGI("xrPerfSettingsSetPerformanceLevelEXT(BOOST) cpu=%d gpu=%d",
                 static_cast<int>(rCpu), static_cast<int>(rGpu));
        }
    }

    XrReferenceSpaceCreateInfo rsci{XR_TYPE_REFERENCE_SPACE_CREATE_INFO};
    rsci.poseInReferenceSpace = {{0.0f, 0.0f, 0.0f, 1.0f}, {0.0f, 0.0f, 0.0f}};
    rsci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_LOCAL;
    XR_CHECK(xrCreateReferenceSpace(g_oxr.session, &rsci, &g_oxr.localSpace), "xrCreateReferenceSpace(LOCAL)");

    rsci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW;
    XR_CHECK(xrCreateReferenceSpace(g_oxr.session, &rsci, &g_oxr.viewSpace), "xrCreateReferenceSpace(VIEW)");

    // Select GL_SRGB8_ALPHA8 so Quest 3 compositor decodes UE4's sRGB output accurately (fixes bright washout!)
    uint32_t fmtCount = 0;
    xrEnumerateSwapchainFormats(g_oxr.session, 0, &fmtCount, nullptr);
    std::vector<int64_t> fmts(fmtCount);
    xrEnumerateSwapchainFormats(g_oxr.session, fmtCount, &fmtCount, fmts.data());
    g_oxr.swapFormat = GL_RGBA8;
    for (int64_t f : fmts) {
        if (f == GL_SRGB8_ALPHA8) { g_oxr.swapFormat = GL_SRGB8_ALPHA8; break; }
    }
    LOGI("OpenXR swapchain format=0x%llx (sRGB=%d, copyImg=%d)",
         static_cast<unsigned long long>(g_oxr.swapFormat),
         g_oxr.swapFormat == GL_SRGB8_ALPHA8 ? 1 : 0,
         g_pfnCopyImageSubData ? 1 : 0);

    // Create 1 Cinema Quad swapchain (2400x1080) + 2 Stereo Eye swapchains (1200x1080 each)
    if (!create_swapchain_set(kTargetWidth, kTargetHeight, g_oxr.quadSwap)) return false;
    if (!create_swapchain_set(kEyeWidth, kEyeHeight, g_oxr.eyeSwap[0])) return false;
    if (!create_swapchain_set(kEyeWidth, kEyeHeight, g_oxr.eyeSwap[1])) return false;

    if (!init_openxr_actions()) {
        LOGW("OpenXR actions init failed; continuing with video only");
    }

    // Reset battle mode, UI cursor & First-Person flags on cold boot so Title/Menus start in 2D Cinema
    if (FILE* bf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_mode_in_battle.txt", "w")) {
        std::fputs("0", bf);
        std::fclose(bf);
    }
    write_vr_ui_cursor_mode(false);
    std::remove("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ui_cursor_req.txt");
    write_vr_first_person(false);
    write_vr_spectator_cam(false);
    g_vrAdsActive.store(false, std::memory_order_relaxed);
    g_vrAdsLeftAim.store(false, std::memory_order_relaxed);
    if (FILE* af = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ads_active.txt", "w")) {
        std::fputs("0", af);
        std::fclose(af);
    }
    if (FILE* tf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ads_target.txt", "w")) {
        std::fputs("0 0 0", tf);
        std::fclose(tf);
    }
    g_vrPickupListOpen.store(false, std::memory_order_relaxed);
    if (FILE* pf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_pickup_list.txt", "w")) {
        std::fputs("0", pf);
        std::fclose(pf);
    }
    if (FILE* rf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_pickup_rsy.txt", "w")) {
        std::fputs("0", rf);
        std::fclose(rf);
    }

    g_oxr.initialized = true;
    LOGI("OpenXR Phase 2 initialized OK! quad=%dx%d eyes=2x(%dx%d)",
         kTargetWidth, kTargetHeight, kEyeWidth, kEyeHeight);
    return true;
}

void recenter_all(XrTime displayTime) {
    XrSpaceLocation loc{XR_TYPE_SPACE_LOCATION};
    if (XR_SUCCEEDED(xrLocateSpace(g_oxr.viewSpace, g_oxr.localSpace, displayTime, &loc)) &&
        (loc.locationFlags & XR_SPACE_LOCATION_POSITION_VALID_BIT) &&
        (loc.locationFlags & XR_SPACE_LOCATION_ORIENTATION_VALID_BIT)) {
        const auto& q = loc.pose.orientation;
        float siny = 2.0f * (q.w * q.y + q.x * q.z);
        float cosy = 1.0f - 2.0f * (q.y * q.y + q.x * q.x);
        float yaw = std::atan2(siny, cosy);

        // Update 2D cinema quad pose in front of the user (slightly lowered -14 cm for comfortable gaze)
        float fx = -std::sin(yaw);
        float fz = -std::cos(yaw);
        constexpr float kDist = 2.15f;
        g_oxr.quadPose.position.x = loc.pose.position.x + fx * kDist;
        g_oxr.quadPose.position.y = loc.pose.position.y - 0.14f;
        g_oxr.quadPose.position.z = loc.pose.position.z + fz * kDist;
        g_oxr.quadPose.orientation = {0.0f, std::sin(yaw * 0.5f), 0.0f, std::cos(yaw * 0.5f)};
        g_oxr.quadPlaced = true;

        // Update 3D Stereo head origin so looking forward starts at zero offset
        pthread_mutex_lock(&g_viewsMtx);
        g_sharedViews.originPos = loc.pose.position;
        g_sharedViews.originYaw = yaw;
        g_sharedViews.hasOrigin = true;
        g_sharedViews.qHead = 0;
        g_sharedViews.qCount = 0;
        g_sharedViews.hasLastSubmitted = false;
        pthread_mutex_unlock(&g_viewsMtx);
        g_fpYawSampleValid.store(false, std::memory_order_relaxed);
        g_fpHeadYawCompFrames.store(0, std::memory_order_relaxed);

        LOGI("Recentered VR origin & quad (yaw=%.1f deg)", yaw * kRadToDeg);
    }
}

void poll_openxr_events() {
    XrEventDataBuffer ev{XR_TYPE_EVENT_DATA_BUFFER};
    while (xrPollEvent(g_oxr.instance, &ev) == XR_SUCCESS) {
        if (ev.type == XR_TYPE_EVENT_DATA_SESSION_STATE_CHANGED) {
            auto* sc = reinterpret_cast<XrEventDataSessionStateChanged*>(&ev);
            g_oxr.sessionState = sc->state;
            LOGI("OpenXR session state -> %d", static_cast<int>(sc->state));
            if (sc->state == XR_SESSION_STATE_READY && !g_oxr.sessionRunning) {
                XrSessionBeginInfo sbi{XR_TYPE_SESSION_BEGIN_INFO};
                sbi.primaryViewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO;
                if (XR_SUCCEEDED(xrBeginSession(g_oxr.session, &sbi))) {
                    g_oxr.sessionRunning = true;
                    g_oxr.quadPlaced = false;
                    LOGI("xrBeginSession succeeded!");
                }
            } else if (sc->state == XR_SESSION_STATE_STOPPING && g_oxr.sessionRunning) {
                xrEndSession(g_oxr.session);
                g_oxr.sessionRunning = false;
            } else if (sc->state == XR_SESSION_STATE_EXITING ||
                       sc->state == XR_SESSION_STATE_LOSS_PENDING) {
                g_oxr.sessionRunning = false;
                g_oxr.exitRequested = true;
            }
        } else if (ev.type == XR_TYPE_EVENT_DATA_REFERENCE_SPACE_CHANGE_PENDING) {
            g_oxr.quadPlaced = false;
            pthread_mutex_lock(&g_viewsMtx);
            g_sharedViews.hasOrigin = false;
            pthread_mutex_unlock(&g_viewsMtx);
        }
        ev = {XR_TYPE_EVENT_DATA_BUFFER};
    }
}

void sync_touch_plus_to_ue4(XrTime displayTime) {
    if (!g_oxr.actionSet || g_oxr.sessionState != XR_SESSION_STATE_FOCUSED || !g_ue4Base) return;

    XrActiveActionSet active{g_oxr.actionSet, XR_NULL_PATH};
    XrActionsSyncInfo syncInfo{XR_TYPE_ACTIONS_SYNC_INFO};
    syncInfo.countActiveActionSets = 1;
    syncInfo.activeActionSets = &active;
    if (XR_FAILED(xrSyncActions(g_oxr.session, &syncInfo))) return;

    auto getVec2 = [](XrAction a, bool& anyActive) -> XrVector2f {
        XrActionStateGetInfo gi{XR_TYPE_ACTION_STATE_GET_INFO};
        gi.action = a;
        XrActionStateVector2f st{XR_TYPE_ACTION_STATE_VECTOR2F};
        if (XR_SUCCEEDED(xrGetActionStateVector2f(g_oxr.session, &gi, &st)) && st.isActive) {
            anyActive = true;
            return st.currentState;
        }
        return {0.0f, 0.0f};
    };
    auto getFloat = [](XrAction a, bool& anyActive) -> float {
        XrActionStateGetInfo gi{XR_TYPE_ACTION_STATE_GET_INFO};
        gi.action = a;
        XrActionStateFloat st{XR_TYPE_ACTION_STATE_FLOAT};
        if (XR_SUCCEEDED(xrGetActionStateFloat(g_oxr.session, &gi, &st)) && st.isActive) {
            anyActive = true;
            return st.currentState;
        }
        return 0.0f;
    };
    auto getBool = [](XrAction a, bool& anyActive) -> uint8_t {
        XrActionStateGetInfo gi{XR_TYPE_ACTION_STATE_GET_INFO};
        gi.action = a;
        XrActionStateBoolean st{XR_TYPE_ACTION_STATE_BOOLEAN};
        if (XR_SUCCEEDED(xrGetActionStateBoolean(g_oxr.session, &gi, &st)) && st.isActive) {
            anyActive = true;
            return st.currentState ? 1 : 0;
        }
        return 0;
    };

    bool anyActive = false;
    XrVector2f ls = getVec2(g_oxr.actLeftStick, anyActive);
    XrVector2f rs = getVec2(g_oxr.actRightStick, anyActive);
    float lt = getFloat(g_oxr.actLeftTrigger, anyActive);
    float rt = getFloat(g_oxr.actRightTrigger, anyActive);
    float lg = getFloat(g_oxr.actLeftGrip, anyActive);
    float rg = getFloat(g_oxr.actRightGrip, anyActive);
    uint8_t bA    = getBool(g_oxr.actBtnA, anyActive);
    uint8_t bB    = getBool(g_oxr.actBtnB, anyActive);
    uint8_t bX    = getBool(g_oxr.actBtnX, anyActive);
    uint8_t bY    = getBool(g_oxr.actBtnY, anyActive);
    uint8_t bL3   = getBool(g_oxr.actBtnL3, anyActive);
    uint8_t bR3   = getBool(g_oxr.actBtnR3, anyActive);
    uint8_t bMenu = getBool(g_oxr.actBtnMenu, anyActive);

    if (!anyActive) return;

    // Hotkey 1: L3 + R3 together -> Recenter VR origin & cinema quad
    if (bL3 && bR3) {
        g_oxr.r3ConsumedByRecenter = true;
        g_oxr.l3ConsumedByRecenter = true;
        if (!g_oxr.recenterLatch) {
            recenter_all(displayTime);
            g_oxr.recenterLatch = true;
        }
    } else {
        g_oxr.recenterLatch = false;
    }

    // Hotkey 2: Left Menu button -> (In Battle VR) toggle fixed HUD visibility + world-anchored gaze pointer
    // (does NOT lock character movement/camera, and NEVER hides dynamic interactive popups like loot boxes/Chocobo Stops!)
    bool inBattleVr = g_stereoMode.load(std::memory_order_relaxed);
    if (bMenu && !g_oxr.menuPrev && inBattleVr) {
        bool nextUi = !g_vrUiCursorMode.load(std::memory_order_relaxed);
        if (nextUi) {
            g_oxr.hudQuadPlaced = false; // Anchor fresh at the exact direction user is looking right now
        }
        write_vr_ui_cursor_mode(nextUi);
        LOGI("=== VR Battle Fixed HUD (Left Menu) -> %s ===",
             nextUi ? "SHOWN (world-anchored, gaze mouse pointer, movement free)"
                    : "HIDDEN (dynamic UI still visible)");
    }
    g_oxr.menuPrev = (bMenu != 0);

    // Hotkey 3: Right Thumbstick click (R3) alone in Battle VR:
    //  - DOUBLE-CLICK (<= 380 ms): Toggle Comfort Free-Orbit Pulled-Back 3P Spectator Camera (world-locked, zero motion sickness!)
    //  - SINGLE-CLICK: Exit Spectator back to 3P if active, otherwise toggle First-Person <-> Third-Person VR!
    // Trigger on release only if L3 wasn't also pressed during the click (protects L3+R3 recenter).
    constexpr XrTime kR3DoubleClickNs = 380000000LL; // 380 ms
    if (!bR3 && g_oxr.r3Prev) {
        if (!g_oxr.r3ConsumedByRecenter && inBattleVr) {
            if (g_oxr.r3PendingSingle && (displayTime - g_oxr.r3FirstReleaseTime) <= kR3DoubleClickNs) {
                // Double-click R3 -> toggle Comfort Spectator 3P camera!
                g_oxr.r3PendingSingle = false;
                bool nextSpec = !g_vrSpectatorCam.load(std::memory_order_relaxed);
                if (nextSpec) {
                    if (g_vrFirstPerson.load(std::memory_order_relaxed)) {
                        write_vr_first_person(false);
                    }
                    write_vr_spectator_cam(true);
                    recenter_all(displayTime);
                } else {
                    write_vr_spectator_cam(false);
                }
                LOGI("=== VR Camera Mode (R3 DOUBLE-CLICK) -> %s ===",
                     nextSpec ? "COMFORT SPECTATOR 3P (world-locked, pulled back, free orbit)"
                              : "NORMAL THIRD-PERSON VR");
            } else {
                g_oxr.r3PendingSingle = true;
                g_oxr.r3FirstReleaseTime = displayTime;
            }
        }
        g_oxr.r3ConsumedByRecenter = false;
    }
    if (g_oxr.r3PendingSingle && (!inBattleVr || (displayTime - g_oxr.r3FirstReleaseTime) > kR3DoubleClickNs)) {
        g_oxr.r3PendingSingle = false;
        if (inBattleVr) {
            if (g_vrSpectatorCam.load(std::memory_order_relaxed)) {
                write_vr_spectator_cam(false);
                LOGI("=== VR Camera Mode (R3) -> EXIT SPECTATOR -> NORMAL THIRD-PERSON VR ===");
            } else {
                bool nextFp = !g_vrFirstPerson.load(std::memory_order_relaxed);
                write_vr_first_person(nextFp);
                g_fpPitchSampleValid.store(false, std::memory_order_relaxed);
                g_fpYawSampleValid.store(false, std::memory_order_relaxed);
                g_fpHeadYawCompFrames.store(0, std::memory_order_relaxed);
                g_oxr.fpWrongSignStreak = 0;
                g_oxr.fpWrongYawSignStreak = 0;
                if (nextFp) {
                    recenter_all(displayTime);
                }
                LOGI("=== VR Camera Mode (R3) -> %s ===",
                     nextFp ? "FIRST-PERSON VR (neck-locked, horiz-tethered, 2-way yaw lock)"
                            : "THIRD-PERSON VR");
            }
        }
    }
    if (!bL3) {
        g_oxr.l3ConsumedByRecenter = false;
    }
    g_oxr.r3Prev = (bR3 != 0);

    bool specCamActive = inBattleVr && g_vrSpectatorCam.load(std::memory_order_relaxed);
    bool fpActive = inBattleVr && !specCamActive && g_vrFirstPerson.load(std::memory_order_relaxed);
    // In Battle VR, ADS / Scope Zoom is mapped to Right Grip (rg, second trigger on the right controller),
    // while Right Index Trigger (rt) shoots and Left Index Trigger (lt) takes the old Right Grip (RB) function!
    bool adsTriggerHeld = inBattleVr && (rg > 0.50f);
    g_vrAdsHeld.store(fpActive && adsTriggerHeld, std::memory_order_relaxed);

    // Poll gun ADS active flag from BattleSystem.lua only while Right Grip is held in Battle VR (zero disk I/O otherwise!)
    if (adsTriggerHeld) {
        if ((g_oxr.frameCounter % 2) == 0 || !g_vrAdsActive.load(std::memory_order_relaxed)) {
            if (FILE* af = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ads_active.txt", "r")) {
                int v = 0;
                if (std::fscanf(af, "%d", &v) == 1) {
                    g_vrAdsActive.store(v != 0, std::memory_order_relaxed);
                }
                std::fclose(af);
            }
        }
    } else {
        g_vrAdsActive.store(false, std::memory_order_relaxed);
    }

    bool adsLeftAimNow = adsTriggerHeld && g_vrAdsActive.load(std::memory_order_relaxed) &&
                         (g_oxr.rightAimSpace != XR_NULL_HANDLE);

    // Poll pickup/loot-box item list open flag from BattleSystem.lua (~18 Hz in Battle VR)
    if (inBattleVr) {
        if ((g_oxr.frameCounter % 4) == 0) {
            if (FILE* pf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_pickup_list.txt", "r")) {
                int v = 0;
                if (std::fscanf(pf, "%d", &v) == 1) {
                    g_vrPickupListOpen.store(v != 0, std::memory_order_relaxed);
                }
                std::fclose(pf);
            }
        }
    } else {
        g_vrPickupListOpen.store(false, std::memory_order_relaxed);
    }

    // While Left Menu HUD is open (and not in ADS): lock Right Stick VERTICAL to scroll any ScrollBox /
    // ListView / Options list under the gaze cursor via FStAnalogCursor (camera pitch stays locked!),
    // while Right Stick HORIZONTAL keeps turning the camera normally!
    // Exception: Left Trigger / Left Grip held (materia charge/aim) gives the vertical axis back to the
    // camera pitch, which sets the materia target distance with a gamepad.
    bool materiaAimHeld = inBattleVr && !adsLeftAimNow && (lt > 0.50f || lg > 0.55f);
    if (materiaAimHeld != g_vrMateriaAimHeld.load(std::memory_order_relaxed)) {
        g_vrMateriaAimHeld.store(materiaAimHeld, std::memory_order_relaxed);
        LOGI("[VR_MATERIA] Left trigger/grip %s -> Right Stick vertical %s", materiaAimHeld ? "held" : "released",
             materiaAimHeld ? "drives camera pitch (materia distance)" : "back to HUD scroll / head pitch");
    }
    bool menuScrollActive = inBattleVr && !adsLeftAimNow && !materiaAimHeld &&
                            g_vrUiCursorMode.load(std::memory_order_relaxed);
    // While a selectable pickup/loot-box item list is open (with Left Menu closed and not in ADS):
    // lock Right Stick VERTICAL to scroll up/down the pickup list!
    bool pickupListScrollActive = inBattleVr && !adsLeftAimNow && !menuScrollActive && !materiaAimHeld &&
                                  g_vrPickupListOpen.load(std::memory_order_relaxed);
    if (pickupListScrollActive) {
        int8_t nextDir = g_oxr.pickupRsyDir;
        if (rs.y > 0.45f)       nextDir =  1;
        else if (rs.y < -0.45f) nextDir = -1;
        else if (std::fabs(rs.y) < 0.25f) nextDir = 0;
        if (nextDir != g_oxr.pickupRsyDir) {
            g_oxr.pickupRsyDir = nextDir;
            if (FILE* rf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_pickup_rsy.txt", "w")) {
                std::fprintf(rf, "%d", static_cast<int>(nextDir));
                std::fclose(rf);
            }
        }
    } else if (g_oxr.pickupRsyDir != 0) {
        g_oxr.pickupRsyDir = 0;
        if (FILE* rf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_pickup_rsy.txt", "w")) {
            std::fputs("0", rf);
            std::fclose(rf);
        }
    }

    // Aim steering in Battle VR:
    //  A) While holding Left Trigger (LT) in gun ADS/scope zoom (1P or 3P): write exact 72 Hz target
    //     (targetPitch, targetYaw) to vr_ads_target.txt for INSTANTANEOUS direct rotation in BattleSystem.lua
    //     (zero stick-speed lag even on 4x/8x sniper scopes!).
    //  B) Outside ADS in Battle VR: apply AAA FPS radial precision curve on Right Stick + exact compensation
    //     for UE4 DefaultInput.ini's 0.25 per-axis DeadZone (silky micro-aiming, zero deadzone jump!).
    auto shape_fps_right_stick = [](float rx, float ry, float& ox, float& oy) {
        constexpr float kDz = 0.06f;
        float mag = std::sqrt(rx * rx + ry * ry);
        if (mag <= kDz) {
            ox = 0.0f;
            oy = 0.0f;
            return;
        }
        float t = (mag - kDz) / (1.0f - kDz);
        if (t > 1.0f) t = 1.0f;
        // Precision exponential curve: ultra-fine micro-touch near center, crisp full turn at rim
        float curved = 0.12f * t + 0.88f * std::pow(t, 2.5f);
        float vx = (rx / mag) * curved;
        float vy = (ry / mag) * curved * 0.72f; // gentler vertical pitch for steady horizontal tracking
        // Pre-compensate UE4's hardcoded Gamepad_RightX/Y DeadZone=0.25 in DefaultInput.ini so micro-inputs
        // aren't dropped to 0 or jumped abruptly across 0.25!
        auto undo_ue_dz = [](float v) -> float {
            constexpr float kUeDz = 0.25f;
            float av = std::fabs(v);
            if (av < 1e-4f) return 0.0f;
            float out = kUeDz + av * (1.0f - kUeDz);
            if (out > 1.0f) out = 1.0f;
            return (v > 0.0f) ? out : -out;
        };
        ox = undo_ue_dz(vx);
        oy = undo_ue_dz(vy);
    };

    float outRightX = rs.x;
    float outRightY = rs.y;
    if (specCamActive && !menuScrollActive && !pickupListScrollActive) {
        // In Comfort Spectator 3P Camera: Right Stick orbits the spectator camera cleanly via vr_spec_orbit.txt
        // without injecting camera rotation into UE4 PlayerController (so Laya bot aiming is never disturbed!).
        outRightX = 0.0f;
        outRightY = 0.0f;
        float ox = (std::fabs(rs.x) > 0.12f) ? rs.x : 0.0f;
        float oy = (std::fabs(rs.y) > 0.12f) ? rs.y : 0.0f;
        bool nonZero = (ox != 0.0f || oy != 0.0f);
        if (nonZero || g_oxr.specOrbitNonZero) {
            g_oxr.specOrbitNonZero = nonZero;
            if (FILE* of = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_spec_orbit.txt", "w")) {
                std::fprintf(of, "%.3f %.3f", ox, oy);
                std::fclose(of);
            }
        }
    } else if (inBattleVr && !adsLeftAimNow) {
        if (g_oxr.specOrbitNonZero) {
            g_oxr.specOrbitNonZero = false;
            if (FILE* of = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_spec_orbit.txt", "w")) {
                std::fputs("0 0", of);
                std::fclose(of);
            }
        }
        if (menuScrollActive) {
            // Left Menu open: Right Stick horizontal turns camera normally; raw vertical drives
            // FStAnalogCursor's native ScrollBox/ListView scrollbar (consumed so camera pitch stays locked!)
            float dummyY = 0.0f;
            shape_fps_right_stick(rs.x, 0.0f, outRightX, dummyY);
            outRightY = (std::fabs(rs.y) > 0.12f) ? rs.y : 0.0f;
        } else {
            // Lock Right Stick vertical axis when scrolling an open pickup/loot-box item list (horizontal stays normal!)
            float camRsY = pickupListScrollActive ? 0.0f : rs.y;
            shape_fps_right_stick(rs.x, camRsY, outRightX, outRightY);
        }
    }

    if (adsLeftAimNow) {
        g_fpHeadYawCompFrames.store(0, std::memory_order_relaxed);
        outRightX = 0.0f;
        outRightY = 0.0f;
        XrSpaceLocation aimLoc{XR_TYPE_SPACE_LOCATION};
        bool aimOriOk = XR_SUCCEEDED(xrLocateSpace(g_oxr.rightAimSpace, g_oxr.localSpace, displayTime, &aimLoc)) &&
                        ((aimLoc.locationFlags & XR_SPACE_LOCATION_ORIENTATION_VALID_BIT) != 0);
        if (aimOriOk && g_fpPitchSampleValid.load(std::memory_order_acquire) &&
            g_fpYawSampleValid.load(std::memory_order_acquire)) {
            float gameYaw   = g_fpLastGameYaw.load(std::memory_order_relaxed);
            float gamePitch = g_fpLastGamePitch.load(std::memory_order_relaxed);
            FRotator aimRot = quat_to_rotator(openxr_to_ue_quat(aimLoc.pose.orientation));
            float ctrlYaw   = norm_angle_180(aimRot.Yaw);
            // Compensate Meta Quest 3 Touch Plus /input/aim/pose natural upward tilt (~+28 deg in comfortable
            // trigger grip) so ADS/scope aim sits right at the physical level of the right controller!
            constexpr float kAdsCtrlPitchOffsetDeg = -28.0f;
            float rawCtrlPitch = aimRot.Pitch;
            float ctrlPitch = rawCtrlPitch + kAdsCtrlPitchOffsetDeg;

            if (!g_oxr.adsAimActive) {
                float relHeadYaw = g_fpLastRelHeadYaw.load(std::memory_order_relaxed);
                float rawHeadYaw = g_lastRawHeadYaw.load(std::memory_order_relaxed);
                float worldHeadYaw = norm_angle_180(gameYaw + relHeadYaw);
                g_oxr.adsRoomToWorldYaw = norm_angle_180(worldHeadYaw - rawHeadYaw);
                g_oxr.adsPitchNudge = 0.0f;
                g_oxr.adsAimActive = true;
                g_oxr.adsFiltInit = false;
                LOGI("[VR_ADS] Right-controller direct 72Hz aim ON (ctrlYaw=%.1f rawPitch=%.1f adjPitch=%.1f gamePitch=%.1f roomToWorld=%.1f)",
                     ctrlYaw, rawCtrlPitch, ctrlPitch, gamePitch, g_oxr.adsRoomToWorldYaw);
            }

            // Optional smooth manual Right Stick nudge while aiming with left controller
            if (std::fabs(rs.x) > 0.08f) {
                g_oxr.adsRoomToWorldYaw = norm_angle_180(g_oxr.adsRoomToWorldYaw + rs.x * 1.6f);
            }
            if (std::fabs(rs.y) > 0.08f) {
                g_oxr.adsPitchNudge += rs.y * 1.2f;
                if (g_oxr.adsPitchNudge >  35.0f) g_oxr.adsPitchNudge =  35.0f;
                if (g_oxr.adsPitchNudge < -35.0f) g_oxr.adsPitchNudge = -35.0f;
            }

            float rawTargetYaw = norm_angle_180(g_oxr.adsRoomToWorldYaw + ctrlYaw);
            float rawTargetPitch = ctrlPitch + g_oxr.adsPitchNudge;
            if (rawTargetPitch >  70.0f) rawTargetPitch =  70.0f;
            if (rawTargetPitch < -70.0f) rawTargetPitch = -70.0f;

            // Adaptive One-Euro micro-filter: 100% instantaneous (alpha=1.0) on hand movement >1.5 deg/frame,
            // gentle tremor smoothing (alpha=0.40) only when holding rock-steady on a distant sniper target!
            if (!g_oxr.adsFiltInit) {
                g_oxr.adsFiltYaw = rawTargetYaw;
                g_oxr.adsFiltPitch = rawTargetPitch;
                g_oxr.adsFiltInit = true;
            } else {
                float dY = norm_angle_180(rawTargetYaw - g_oxr.adsFiltYaw);
                float dP = rawTargetPitch - g_oxr.adsFiltPitch;
                float speed = std::sqrt(dY * dY + dP * dP);
                float alpha = 0.40f + 0.60f * std::min(1.0f, speed / 1.5f);
                g_oxr.adsFiltYaw = norm_angle_180(g_oxr.adsFiltYaw + dY * alpha);
                g_oxr.adsFiltPitch = g_oxr.adsFiltPitch + dP * alpha;
            }

            if (FILE* tf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ads_target.txt", "w")) {
                std::fprintf(tf, "1 %.3f %.3f", g_oxr.adsFiltPitch, g_oxr.adsFiltYaw);
                std::fclose(tf);
            }
        }
        g_vrAdsLeftAim.store(g_oxr.adsAimActive, std::memory_order_release);
    } else {
        if (g_oxr.adsAimActive) {
            g_oxr.adsAimActive = false;
            g_oxr.adsFiltInit = false;
            g_oxr.fpPrevYawCmd = 0.0f;
            g_oxr.fpPrevPitchCmd = 0.0f;
            if (FILE* tf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ads_target.txt", "w")) {
                std::fputs("0 0 0", tf);
                std::fclose(tf);
            }
            LOGI("[VR_ADS] Direct 72Hz aim OFF");
        }
        g_vrAdsLeftAim.store(false, std::memory_order_release);
    }

    if (!adsLeftAimNow && fpActive) {
        if (materiaAimHeld) {
            // First person + materia charge: the stick pitch (shaped above) sets the target distance; the
            // head-pitch follow resumes on release.
            g_oxr.fpPrevPitchCmd = 0.0f;
        } else if (!menuScrollActive) {
            outRightY = 0.0f;
            if (g_fpPitchSampleValid.load(std::memory_order_acquire)) {
                float gamePitch = g_fpLastGamePitch.load(std::memory_order_relaxed);
                float hmdPitch  = g_fpLastHmdPitch.load(std::memory_order_relaxed);
                if (hmdPitch > 70.0f)  hmdPitch = 70.0f;
                if (hmdPitch < -70.0f) hmdPitch = -70.0f;
                float pitchErr = hmdPitch - gamePitch;

                // Auto-verify sign against actual gamePitch response (handles Invert-Y user option!)
                if (std::fabs(g_oxr.fpPrevPitchCmd) > 0.25f && std::fabs(g_oxr.fpPrevPitchErr) > 4.0f) {
                    float deltaGame = gamePitch - g_oxr.fpPrevGamePitch;
                    if (deltaGame * g_oxr.fpPrevPitchErr < -0.35f) {
                        if (++g_oxr.fpWrongSignStreak >= 4) {
                            g_oxr.fpPitchSign = -g_oxr.fpPitchSign;
                            g_oxr.fpWrongSignStreak = 0;
                            LOGI("VR First-Person head-aim pitch sign auto-flipped -> %.1f", g_oxr.fpPitchSign);
                        }
                    } else if (deltaGame * g_oxr.fpPrevPitchErr > 0.20f) {
                        g_oxr.fpWrongSignStreak = 0;
                    }
                }

                if (std::fabs(pitchErr) > 0.8f) {
                    float cmd = pitchErr / 24.0f;
                    if (cmd > 1.0f)  cmd = 1.0f;
                    if (cmd < -1.0f) cmd = -1.0f;
                    outRightY = cmd * g_oxr.fpPitchSign;
                }
                g_oxr.fpPrevGamePitch = gamePitch;
                g_oxr.fpPrevPitchErr  = pitchErr;
                g_oxr.fpPrevPitchCmd  = outRightY;
            }
        }

        if (std::fabs(rs.x) < 0.06f && g_fpYawSampleValid.load(std::memory_order_acquire)) {
            float gameYaw    = g_fpLastGameYaw.load(std::memory_order_relaxed);
            float relHeadYaw = g_fpLastRelHeadYaw.load(std::memory_order_relaxed);
            float absYaw     = std::fabs(relHeadYaw);

            // Auto-verify yaw sign (handles Invert-X user option!)
            if (std::fabs(g_oxr.fpPrevYawCmd) > 0.25f && std::fabs(g_oxr.fpPrevYawErr) > 4.0f) {
                float deltaYaw = norm_angle_180(gameYaw - g_oxr.fpPrevGameYaw);
                if (deltaYaw * g_oxr.fpPrevYawErr < -0.35f) {
                    if (++g_oxr.fpWrongYawSignStreak >= 4) {
                        g_oxr.fpYawSign = -g_oxr.fpYawSign;
                        g_oxr.fpWrongYawSignStreak = 0;
                        LOGI("VR First-Person head-yaw follow sign auto-flipped -> %.1f", g_oxr.fpYawSign);
                    }
                } else if (deltaYaw * g_oxr.fpPrevYawErr > 0.20f) {
                    g_oxr.fpWrongYawSignStreak = 0;
                }
            }

            // Smooth 1:1 headset-to-body yaw follow (3.0 deg deadzone, gentle proportional ramp without harsh step)
            if (absYaw > 3.0f) {
                float cmdX = relHeadYaw / 18.0f;
                if (cmdX > 1.0f)  cmdX = 1.0f;
                if (cmdX < -1.0f) cmdX = -1.0f;
                if (std::fabs(cmdX) < 0.10f) cmdX = (relHeadYaw > 0.0f) ? 0.10f : -0.10f;
                outRightX = cmdX * g_oxr.fpYawSign;
                g_fpHeadYawCompFrames.store(2, std::memory_order_relaxed);
                g_oxr.fpPrevGameYaw = gameYaw;
                g_oxr.fpPrevYawErr  = relHeadYaw;
                g_oxr.fpPrevYawCmd  = outRightX;
            } else {
                g_oxr.fpPrevYawCmd = 0.0f;
            }
        } else {
            // Manual Right Stick turn: never cancel intentional stick rotation!
            g_oxr.fpPrevYawCmd = 0.0f;
            g_fpHeadYawCompFrames.store(0, std::memory_order_relaxed);
        }
    } else {
        g_fpHeadYawCompFrames.store(0, std::memory_order_relaxed);
    }

    auto* mtx = reinterpret_cast<pthread_mutex_t*>(g_ue4Base + kRvaInputMutex);
    auto* dev0 = reinterpret_cast<uint8_t*>(g_ue4Base + kRvaDeviceMapping);
    auto* old0 = reinterpret_cast<uint8_t*>(g_ue4Base + kRvaOldControllerData);
    auto* new0 = reinterpret_cast<uint8_t*>(g_ue4Base + kRvaNewControllerData);
    auto* allow = reinterpret_cast<uint8_t*>(g_ue4Base + kRvaAllowControllers);

    pthread_mutex_lock(mtx);
    *allow = 1;
    *reinterpret_cast<int32_t*>(dev0 + 0x00) = 0;
    *reinterpret_cast<int32_t*>(dev0 + 0x30) = 1;
    *reinterpret_cast<int32_t*>(old0 + 0x00) = 0;
    *reinterpret_cast<int32_t*>(new0 + 0x00) = 0;

    // Movement, camera, and actions ALWAYS stay unlocked (even while toggleable HUD + laser pointer are open!)
    // In 2D Cinema menus (!inBattleVr), Right Trigger (rt) also acts as A-click to match native Quest laser UX!
    // In Battle VR (inBattleVr), swap B <-> Y so Melee Attack (originally Y) is on B (right hand) and old B moves to Y!
    new0[0x04] = (bA || (!inBattleVr && rt > 0.55f)) ? 1 : 0;
    new0[0x05] = inBattleVr ? bY : bB;
    new0[0x06] = bX;
    new0[0x07] = inBattleVr ? bB : bY;
    // Left Menu is dedicated to toggling the VR fixed HUD in Battle
    new0[0x0a] = inBattleVr ? 0 : bMenu;
    if (inBattleVr) {
        // In Battle VR:
        //  - Right Grip (rg, second trigger on right hand) -> UE4 LeftTrigger (ADS / Scope Zoom + right-hand 6DoF aim)
        //  - Right Trigger (rt) -> UE4 RightTrigger (Shoot)
        //  - Left Trigger (lt, old zoom trigger) -> UE4 RightShoulder (RB, old Right Grip function)
        //  - Left Grip (lg) -> UE4 LeftShoulder (LB)
        //  - R3 toggles 1P/3P camera; previous R3 game functions (Signal/Item Ping/Special Materia) -> L3
        new0[0x08] = (lg > 0.55f) ? 1 : 0;
        new0[0x09] = (lt > 0.50f) ? 1 : 0;
        new0[0x0c] = 0;
        new0[0x0d] = (bL3 && !bR3 && !g_oxr.l3ConsumedByRecenter) ? 1 : 0;
        new0[0x0e] = (rg > 0.50f) ? 1 : 0;
        new0[0x0f] = (rt > 0.50f) ? 1 : 0;
        *reinterpret_cast<float*>(new0 + 0x100) = rg;
        *reinterpret_cast<float*>(new0 + 0x104) = rt;
    } else {
        new0[0x08] = (lg > 0.55f) ? 1 : 0;
        new0[0x09] = (rg > 0.55f) ? 1 : 0;
        new0[0x0c] = (bL3 && bR3) ? 0 : bL3;
        new0[0x0d] = (bL3 && bR3) ? 0 : bR3;
        new0[0x0e] = (lt > 0.50f) ? 1 : 0;
        new0[0x0f] = (rt > 0.50f) ? 1 : 0;
        *reinterpret_cast<float*>(new0 + 0x100) = lt;
        *reinterpret_cast<float*>(new0 + 0x104) = rt;
    }

    *reinterpret_cast<float*>(new0 + 0xf0)  = ls.x;
    *reinterpret_cast<float*>(new0 + 0xf4)  = ls.y;
    *reinterpret_cast<float*>(new0 + 0xf8)  = outRightX;
    *reinterpret_cast<float*>(new0 + 0xfc)  = outRightY;
    pthread_mutex_unlock(mtx);
}

void ensure_scene_conv_fbo(int32_t w, int32_t h) {
    if (g_sceneConvFbo != 0 && g_sceneConvW == w && g_sceneConvH == h) return;
    t_inOxrBlit = true;
    GLint prevTex = 0, prevDrawFb = 0;
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &prevTex);
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &prevDrawFb);

    if (g_sceneConvTex == 0) glGenTextures(1, &g_sceneConvTex);
    glBindTexture(GL_TEXTURE_2D, g_sceneConvTex);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, nullptr);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);

    if (g_sceneConvFbo == 0) glGenFramebuffers(1, &g_sceneConvFbo);
    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, g_sceneConvFbo);
    glFramebufferTexture2D(GL_DRAW_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, g_sceneConvTex, 0);
    g_sceneConvW = w;
    g_sceneConvH = h;
    LOGI("Created RGBA8 scene conversion FBO=%u tex=%u (%dx%d)", g_sceneConvFbo, g_sceneConvTex, w, h);

    glBindTexture(GL_TEXTURE_2D, static_cast<GLuint>(prevTex));
    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, static_cast<GLuint>(prevDrawFb));
    t_inOxrBlit = false;
}

// Transfer a rectangle from a GL_TEXTURE_2D into an OpenXR GL_SRGB8_ALPHA8 swapchain image.
// Handles format conversion properly:
//  - GL_RGBA8 / GL_SRGB8_ALPHA8: direct bit-exact glCopyImageSubData (zero double-gamma)
//  - Linear float HDR (GL_RGBA16F / GL_R11F_G11F_B10F / GL_RGB16F): glBlitFramebuffer directly into
//    GL_SRGB8_ALPHA8 swapchain FBO (GPU converts float->8bit + linear->sRGB!)
//  - Other normalized formats (e.g. GL_RGB10_A2): glBlitFramebuffer -> scratch GL_RGBA8 (unpacks 10-bit
//    without double-gamma) -> glCopyImageSubData into GL_SRGB8_ALPHA8!
void copy_tex_region_to_swapchain(GLuint srcTex, GLint srcFmt,
                                  int32_t srcX, int32_t srcY, int32_t w, int32_t h,
                                  OxrSwapchainSet& dstSwap, uint32_t imgIdx,
                                  bool* useCopyImgFlag, const char* tag) {
    bool isRgba8Compat = (srcFmt == GL_RGBA8 || srcFmt == GL_SRGB8_ALPHA8);
    bool isFloatHdr    = (srcFmt == GL_RGBA16F || srcFmt == GL_R11F_G11F_B10F || srcFmt == GL_RGB16F);

    if (isRgba8Compat && g_pfnCopyImageSubData && (!useCopyImgFlag || *useCopyImgFlag)) {
        static int s_checkedMask = 0;
        int bit = (srcTex == g_captureColor) ? 1 : 2;
        bool checkNow = ((s_checkedMask & bit) == 0);
        if (checkNow) {
            while (glGetError() != GL_NO_ERROR) {}
        }
        g_pfnCopyImageSubData(
            srcTex, GL_TEXTURE_2D, 0, srcX, srcY, 0,
            dstSwap.images[imgIdx].image, GL_TEXTURE_2D, 0, 0, 0, 0,
            w, h, 1);
        if (checkNow) {
            s_checkedMask |= bit;
            GLenum err = glGetError();
            if (err != GL_NO_ERROR) {
                LOGW("glCopyImageSubData(%s tex=%u fmt=0x%x) GL err=0x%x; falling back to blit",
                     tag, srcTex, srcFmt, err);
                if (useCopyImgFlag) *useCopyImgFlag = false;
            } else {
                LOGI("glCopyImageSubData(%s tex=%u fmt=0x%x) verified OK!", tag, srcTex, srcFmt);
                return;
            }
        } else {
            return;
        }
    }

    // Format conversion blit path (NEVER raw-bit-copies RGB10_A2 / R11F_G11F_B10F / RGBA16F!)
    t_inOxrBlit = true;
    GLint prevDraw = 0, prevRead = 0;
    GLboolean prevScissor = glIsEnabled(GL_SCISSOR_TEST);
    GLboolean prevMask[4] = {GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE};
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &prevDraw);
    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &prevRead);
    glGetBooleanv(GL_COLOR_WRITEMASK, prevMask);

    glDisable(GL_SCISSOR_TEST);
    if (g_origGlColorMask) g_origGlColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    else                   glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);

    GLuint readFbo = g_captureFbo;
    if (srcTex != g_captureColor) {
        if (g_sceneReadFbo == 0) glGenFramebuffers(1, &g_sceneReadFbo);
        readFbo = g_sceneReadFbo;
        g_origGlBindFramebuffer(GL_READ_FRAMEBUFFER, readFbo);
        glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, srcTex, 0);
    } else {
        g_origGlBindFramebuffer(GL_READ_FRAMEBUFFER, readFbo);
    }

    if (!isFloatHdr && g_pfnCopyImageSubData && dstSwap.width == w && dstSwap.height == h) {
        // Unpack non-float format (e.g. GL_RGB10_A2 holding sRGB values) -> GL_RGBA8 -> bit-exact sRGB swapchain
        ensure_scene_conv_fbo(w, h);
        g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, g_sceneConvFbo);
        glBlitFramebuffer(srcX, srcY, srcX + w, srcY + h,
                          0, 0, w, h,
                          GL_COLOR_BUFFER_BIT, GL_NEAREST);
        g_pfnCopyImageSubData(
            g_sceneConvTex, GL_TEXTURE_2D, 0, 0, 0, 0,
            dstSwap.images[imgIdx].image, GL_TEXTURE_2D, 0, 0, 0, 0,
            w, h, 1);
    } else {
        // Direct blit into GL_SRGB8_ALPHA8 swapchain FBO (handles linear HDR -> sRGB + scaling)
        g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, dstSwap.fbos[imgIdx]);
        glBlitFramebuffer(srcX, srcY, srcX + w, srcY + h,
                          0, 0, dstSwap.width, dstSwap.height,
                          GL_COLOR_BUFFER_BIT, GL_LINEAR);
    }

    if (g_origGlColorMask) g_origGlColorMask(prevMask[0], prevMask[1], prevMask[2], prevMask[3]);
    else                   glColorMask(prevMask[0], prevMask[1], prevMask[2], prevMask[3]);
    if (prevScissor) glEnable(GL_SCISSOR_TEST);
    g_origGlBindFramebuffer(GL_READ_FRAMEBUFFER, static_cast<GLuint>(prevRead));
    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, static_cast<GLuint>(prevDraw));
    t_inOxrBlit = false;
}

// ---------------------------------------------------------------------------
// Meta Quest Official Degree-Based Optical Comfort Vignette (3D VR Battle ONLY)
// Uses each eye's exact asymmetric OpenXR XrFovf angles so both eyes fuse cleanly
// at optical infinity (zero binocular rivalry), with smooth gradient feathering
// and full GLES state save/restore so UE4's FOpenGLContextState cache stays exact.
// ---------------------------------------------------------------------------

bool ensure_vignette_shader() {
    if (g_vignetteProg != 0 && g_vignetteVao != 0) return true;
    if (g_vignetteFailed) return false;

    static const char* kVertSrc =
        "#version 300 es\n"
        "out vec2 vUV;\n"
        "void main() {\n"
        "    vec2 p = vec2((gl_VertexID == 1) ? 3.0 : -1.0, (gl_VertexID == 2) ? 3.0 : -1.0);\n"
        "    vUV = p * 0.5 + 0.5;\n"
        "    gl_Position = vec4(p, 0.0, 1.0);\n"
        "}\n";

    static const char* kFragSrc =
        "#version 300 es\n"
        "precision mediump float;\n"
        "in vec2 vUV;\n"
        "uniform vec4 uFovTan;\n"
        "uniform vec4 uParams;\n"
        "out vec4 fragColor;\n"
        "void main() {\n"
        "    float rx = mix(uFovTan.x, uFovTan.y, vUV.x);\n"
        "    float ry = mix(uFovTan.z, uFovTan.w, vUV.y);\n"
        "    float theta = atan(length(vec2(rx, ry)));\n"
        "    float t = smoothstep(uParams.x, uParams.x + uParams.y, theta);\n"
        "    float a = t * uParams.z;\n"
        "    if (a < 0.002) discard;\n"
        "    fragColor = vec4(0.003, 0.003, 0.005, a);\n"
        "}\n";

    auto compile = [](GLenum type, const char* src) -> GLuint {
        GLuint sh = glCreateShader(type);
        glShaderSource(sh, 1, &src, nullptr);
        glCompileShader(sh);
        GLint ok = 0;
        glGetShaderiv(sh, GL_COMPILE_STATUS, &ok);
        if (!ok) {
            char buf[256] = {};
            glGetShaderInfoLog(sh, sizeof(buf) - 1, nullptr, buf);
            LOGE("Comfort vignette shader compile failed (type=0x%x): %s", type, buf);
            glDeleteShader(sh);
            return 0;
        }
        return sh;
    };

    GLuint vs = compile(GL_VERTEX_SHADER, kVertSrc);
    GLuint fs = compile(GL_FRAGMENT_SHADER, kFragSrc);
    if (!vs || !fs) {
        if (vs) glDeleteShader(vs);
        if (fs) glDeleteShader(fs);
        g_vignetteFailed = true;
        return false;
    }

    GLuint prog = glCreateProgram();
    glAttachShader(prog, vs);
    glAttachShader(prog, fs);
    glLinkProgram(prog);
    glDeleteShader(vs);
    glDeleteShader(fs);

    GLint linked = 0;
    glGetProgramiv(prog, GL_LINK_STATUS, &linked);
    if (!linked) {
        char buf[256] = {};
        glGetProgramInfoLog(prog, sizeof(buf) - 1, nullptr, buf);
        LOGE("Comfort vignette program link failed: %s", buf);
        glDeleteProgram(prog);
        g_vignetteFailed = true;
        return false;
    }

    GLint prevVao = 0;
    glGetIntegerv(GL_VERTEX_ARRAY_BINDING, &prevVao);
    glGenVertexArrays(1, &g_vignetteVao);
    glBindVertexArray(static_cast<GLuint>(prevVao));

    g_vignetteProg   = prog;
    g_vignetteLocFov = glGetUniformLocation(prog, "uFovTan");
    g_vignetteLocPar = glGetUniformLocation(prog, "uParams");
    LOGI("Compiled Meta optical-angle VR comfort vignette shader prog=%u vao=%u", g_vignetteProg, g_vignetteVao);
    return true;
}

// ownLayer = false: blend the vignette over the eye image in dstFbo (RGB only).
// ownLayer = true : dstFbo is the vignette layer's own image; clear it to transparent and write
//                   unpremultiplied RGBA for the compositor to blend.
void draw_vr_comfort_vignette(GLuint dstFbo, int32_t w, int32_t h, const XrFovf& fov, float intensity,
                              bool ownLayer = false) {
    if (dstFbo == 0 || w <= 0 || h <= 0) return;
    if (intensity <= 0.003f && !ownLayer) return;
    if (!ensure_vignette_shader()) return;

    int32_t mode = g_vrComfortVignetteMode.load(std::memory_order_relaxed);
    // Meta standard optical-angle aperture (calibrated to Quest 3 ~43-53 deg per-eye half-FOV):
    //  - Slides clear inner aperture smoothly from 44 deg -> 23 deg half-angle (20 deg in Strong):
    //      * Running (~0.50): ~33.5 deg inner -> ~43.5 deg outer (67 deg clear center + visible soft rim)
    //      * Vehicles/Chocobo (~0.80): ~27 deg inner -> ~37 deg outer (54 deg clear center)
    //      * High falls/skydive (1.00): 23 deg inner -> 33 deg outer (46 deg clear center)
    //  - 10 deg smoothstep feathering gradient -> soft edge, zero hard ring
    //  - Rim opacity ramps quickly over intensity 0..0.20 to 0.92 (0.96 Strong) without double-attenuation!
    float minInnerDeg = (mode >= 3) ? 20.0f : 23.0f;
    float innerRad    = (44.0f - (44.0f - minInnerDeg) * intensity) * kDegToRad;
    float featherRad  = 10.0f * kDegToRad;
    float alphaRamp   = std::min(1.0f, intensity / 0.20f);
    alphaRamp         = alphaRamp * alphaRamp * (3.0f - 2.0f * alphaRamp); // smoothstep(0, 0.20, intensity)
    float maxAlphaCap = (mode >= 3) ? 0.96f : 0.92f;
    float maxAlpha    = maxAlphaCap * alphaRamp;

    float tanL = std::tan(fov.angleLeft);
    float tanR = std::tan(fov.angleRight);
    float tanD = std::tan(fov.angleDown);
    float tanU = std::tan(fov.angleUp);

    t_inOxrBlit = true;
    GLint prevDrawFb = 0, prevProg = 0, prevVao = 0, prevVp[4] = {0, 0, 0, 0};
    GLint prevSrcRgb = 0, prevDstRgb = 0, prevSrcA = 0, prevDstA = 0;
    GLint prevEqRgb = 0, prevEqA = 0;
    GLboolean prevBlend = glIsEnabled(GL_BLEND);
    GLboolean prevScissor = glIsEnabled(GL_SCISSOR_TEST);
    GLboolean prevDepth = glIsEnabled(GL_DEPTH_TEST);
    GLboolean prevStencil = glIsEnabled(GL_STENCIL_TEST);
    GLboolean prevCull = glIsEnabled(GL_CULL_FACE);
    GLboolean prevMask[4] = {GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE};
    GLfloat prevClear[4] = {0.0f, 0.0f, 0.0f, 0.0f};

    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &prevDrawFb);
    glGetFloatv(GL_COLOR_CLEAR_VALUE, prevClear);
    glGetIntegerv(GL_VIEWPORT, prevVp);
    glGetIntegerv(GL_CURRENT_PROGRAM, &prevProg);
    glGetIntegerv(GL_VERTEX_ARRAY_BINDING, &prevVao);
    glGetIntegerv(GL_BLEND_SRC_RGB, &prevSrcRgb);
    glGetIntegerv(GL_BLEND_DST_RGB, &prevDstRgb);
    glGetIntegerv(GL_BLEND_SRC_ALPHA, &prevSrcA);
    glGetIntegerv(GL_BLEND_DST_ALPHA, &prevDstA);
    glGetIntegerv(GL_BLEND_EQUATION_RGB, &prevEqRgb);
    glGetIntegerv(GL_BLEND_EQUATION_ALPHA, &prevEqA);
    glGetBooleanv(GL_COLOR_WRITEMASK, prevMask);

    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, dstFbo);
    glViewport(0, 0, w, h);
    glDisable(GL_SCISSOR_TEST);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_STENCIL_TEST);
    glDisable(GL_CULL_FACE);
    if (ownLayer) {
        if (g_origGlColorMask) g_origGlColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
        else                   glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
        glDisable(GL_BLEND);
        glClearColor(0.0f, 0.0f, 0.0f, 0.0f);
        glClear(GL_COLOR_BUFFER_BIT);
    } else {
        glEnable(GL_BLEND);
        glBlendEquationSeparate(GL_FUNC_ADD, GL_FUNC_ADD);
        if (g_origGlBlendFuncSeparate) {
            g_origGlBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_ZERO, GL_ONE);
        } else {
            glBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_ZERO, GL_ONE);
        }
        if (g_origGlColorMask) g_origGlColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_FALSE);
        else                   glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_FALSE);
    }

    if (intensity > 0.003f) {
        glUseProgram(g_vignetteProg);
        glBindVertexArray(g_vignetteVao);
        glUniform4f(g_vignetteLocFov, tanL, tanR, tanD, tanU);
        glUniform4f(g_vignetteLocPar, innerRad, featherRad, maxAlpha, 0.0f);
        glDrawArrays(GL_TRIANGLES, 0, 3);
    }

    // Restore exact previous GLES state
    glBindVertexArray(static_cast<GLuint>(prevVao));
    glUseProgram(static_cast<GLuint>(prevProg));
    if (g_origGlColorMask) g_origGlColorMask(prevMask[0], prevMask[1], prevMask[2], prevMask[3]);
    else                   glColorMask(prevMask[0], prevMask[1], prevMask[2], prevMask[3]);
    glBlendEquationSeparate(static_cast<GLenum>(prevEqRgb), static_cast<GLenum>(prevEqA));
    if (g_origGlBlendFuncSeparate) {
        g_origGlBlendFuncSeparate(static_cast<GLenum>(prevSrcRgb), static_cast<GLenum>(prevDstRgb),
                                  static_cast<GLenum>(prevSrcA), static_cast<GLenum>(prevDstA));
    } else {
        glBlendFuncSeparate(static_cast<GLenum>(prevSrcRgb), static_cast<GLenum>(prevDstRgb),
                            static_cast<GLenum>(prevSrcA), static_cast<GLenum>(prevDstA));
    }
    glClearColor(prevClear[0], prevClear[1], prevClear[2], prevClear[3]);
    if (prevBlend) glEnable(GL_BLEND); else glDisable(GL_BLEND);
    if (prevCull) glEnable(GL_CULL_FACE);
    if (prevStencil) glEnable(GL_STENCIL_TEST);
    if (prevDepth) glEnable(GL_DEPTH_TEST);
    if (prevScissor) glEnable(GL_SCISSOR_TEST);
    glViewport(prevVp[0], prevVp[1], prevVp[2], prevVp[3]);
    g_origGlBindFramebuffer(GL_DRAW_FRAMEBUFFER, static_cast<GLuint>(prevDrawFb));
    t_inOxrBlit = false;
}

// ---------------------------------------------------------------------------
// Hooked EGL / GLES / ANativeWindow functions
// ---------------------------------------------------------------------------

int32_t hook_ANativeWindow_getWidth(ANativeWindow* w) {
    force_native_mobile_scale();
    int32_t orig = g_origGetWidth ? g_origGetWidth(w) : kTargetWidth;
    return (orig > 0) ? kTargetWidth : orig;
}

int32_t hook_ANativeWindow_getHeight(ANativeWindow* w) {
    int32_t orig = g_origGetHeight ? g_origGetHeight(w) : kTargetHeight;
    return (orig > 0) ? kTargetHeight : orig;
}

EGLSurface hook_eglCreateWindowSurface(EGLDisplay dpy, EGLConfig cfg,
                                       EGLNativeWindowType win, const EGLint* attrs) {
    EGLSurface s = g_origEglCreateWindowSurf(dpy, cfg, win, attrs);
    if (s != EGL_NO_SURFACE) {
        g_windowSurface = s;
        LOGI("eglCreateWindowSurface -> %p", s);
    }
    return s;
}

EGLBoolean hook_eglQuerySurface(EGLDisplay dpy, EGLSurface surf, EGLint attr, EGLint* val) {
    EGLBoolean ok = g_origEglQuerySurface(dpy, surf, attr, val);
    if (ok && val && surf == g_windowSurface) {
        if (attr == EGL_WIDTH)  *val = kTargetWidth;
        if (attr == EGL_HEIGHT) *val = kTargetHeight;
    }
    return ok;
}

EGLBoolean hook_eglMakeCurrent(EGLDisplay dpy, EGLSurface draw, EGLSurface read, EGLContext ctx) {
    EGLBoolean ok = g_origEglMakeCurrent(dpy, draw, read, ctx);
    if (ok && ctx != EGL_NO_CONTEXT && draw != EGL_NO_SURFACE && draw == g_windowSurface) {
        if (!g_hasRenderThread || !pthread_equal(g_renderThread, pthread_self()) || g_renderContext != ctx) {
            g_renderDisplay = dpy;
            g_renderContext = ctx;
            g_renderThread = pthread_self();
            g_hasRenderThread = true;
            LOGI("Bound UE4 RenderThread EGL context=%p surface=%p", ctx, draw);
        }
        ensure_capture_fbo();
        if (g_captureFbo != 0) {
            t_logicalDrawFb = 0;
            t_logicalReadFb = 0;
            g_origGlBindFramebuffer(GL_FRAMEBUFFER, g_captureFbo);
        }
    }
    return ok;
}

EGLBoolean hook_eglDestroyContext(EGLDisplay dpy, EGLContext ctx) {
    if (ctx == g_renderContext) {
        g_renderContext = EGL_NO_CONTEXT;
        g_captureFbo = 0;
        g_captureColor = 0;
        g_captureDepth = 0;
        g_sceneReadFbo = 0;
        g_sceneConvFbo = 0;
        g_sceneConvTex = 0;
        g_vignetteProg = 0;
        g_vignetteVao = 0;
        g_vignetteLocFov = -1;
        g_vignetteLocPar = -1;
        g_vignetteFailed = false;
        g_sceneConvW = 0;
        g_sceneConvH = 0;
        g_lastSceneFmt = 0;
        g_lastSceneFmtTex = 0;
        g_stereoSceneTex.store(0, std::memory_order_relaxed);
    }
    return g_origEglDestroyContext(dpy, ctx);
}

bool is_dual_layer_ui_pass() {
    return !t_inOxrBlit && is_ue4_render_thread() && t_logicalDrawFb == 0 &&
           g_stereoMode.load(std::memory_order_relaxed) &&
           g_stereoSceneTex.load(std::memory_order_relaxed) != 0;
}

void hook_glColorMask(GLboolean r, GLboolean g, GLboolean b, GLboolean a) {
    // During the transparent 2D UI overlay pass onto BackBuffer (FBO 0), ensure alpha is always
    // written alongside RGB so UI widgets have valid alpha for OpenXR quad compositing.
    if (is_dual_layer_ui_pass() && (r || g || b)) {
        a = GL_TRUE;
    }
    g_origGlColorMask(r, g, b, a);
}

void hook_glBlendFuncSeparate(GLenum srcRGB, GLenum dstRGB, GLenum srcAlpha, GLenum dstAlpha) {
    // Ensure Slate's alpha-blended UI widgets accumulate exact Premultiplied Alpha onto the
    // transparent BackBuffer (cleared to 0,0,0,0) instead of keeping destination alpha=0!
    if (is_dual_layer_ui_pass()) {
        static bool s_loggedBlend = false;
        GLenum origSA = srcAlpha, origDA = dstAlpha;
        if (srcRGB == GL_SRC_ALPHA && dstRGB == GL_ONE_MINUS_SRC_ALPHA &&
            ((srcAlpha == GL_ZERO && dstAlpha == GL_ONE) ||
             (srcAlpha == GL_SRC_ALPHA && dstAlpha == GL_ONE_MINUS_SRC_ALPHA))) {
            srcAlpha = GL_ONE;
            dstAlpha = GL_ONE_MINUS_SRC_ALPHA;
        }
        if (!s_loggedBlend) {
            s_loggedBlend = true;
            LOGI("UI transparent pass glBlendFuncSeparate(0x%x, 0x%x, 0x%x->0x%x, 0x%x->0x%x)",
                 srcRGB, dstRGB, origSA, srcAlpha, origDA, dstAlpha);
        }
    }
    g_origGlBlendFuncSeparate(srcRGB, dstRGB, srcAlpha, dstAlpha);
}

void hook_glBlendFunc(GLenum sfactor, GLenum dfactor) {
    if (is_dual_layer_ui_pass() &&
        sfactor == GL_SRC_ALPHA && dfactor == GL_ONE_MINUS_SRC_ALPHA &&
        g_origGlBlendFuncSeparate) {
        g_origGlBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA,
                                  GL_ONE, GL_ONE_MINUS_SRC_ALPHA);
        return;
    }
    g_origGlBlendFunc(sfactor, dfactor);
}

void hook_glBindFramebuffer(GLenum target, GLuint fb) {
    if (!t_inOxrBlit && is_ue4_render_thread()) {
        if (target == GL_FRAMEBUFFER || target == GL_DRAW_FRAMEBUFFER) t_logicalDrawFb = fb;
        if (target == GL_FRAMEBUFFER || target == GL_READ_FRAMEBUFFER) t_logicalReadFb = fb;
        if (fb == 0) {
            ensure_capture_fbo();
            if (g_captureFbo != 0) fb = g_captureFbo;
        }
    }
    g_origGlBindFramebuffer(target, fb);
}

void hook_glDrawBuffers(GLsizei n, const GLenum* bufs) {
    if (!t_inOxrBlit && is_ue4_render_thread() && g_captureFbo != 0 && t_logicalDrawFb == 0 && n > 0 && n <= 8) {
        GLenum translated[8];
        for (GLsizei i = 0; i < n; ++i) {
            translated[i] = (bufs[i] == GL_BACK) ? GL_COLOR_ATTACHMENT0 : bufs[i];
        }
        g_origGlDrawBuffers(n, translated);
        return;
    }
    g_origGlDrawBuffers(n, bufs);
}

void hook_glReadBuffer(GLenum src) {
    if (!t_inOxrBlit && is_ue4_render_thread() && g_captureFbo != 0 && t_logicalReadFb == 0 && src == GL_BACK) {
        g_origGlReadBuffer(GL_COLOR_ATTACHMENT0);
        return;
    }
    g_origGlReadBuffer(src);
}

void translate_invalidate(FnGlInvalidateFB orig, GLenum target, GLsizei n, const GLenum* atts) {
    bool isDefault = (target == GL_READ_FRAMEBUFFER) ? (t_logicalReadFb == 0) : (t_logicalDrawFb == 0);
    if (!t_inOxrBlit && is_ue4_render_thread() && g_captureFbo != 0 && isDefault && n > 0 && n <= 8) {
        GLenum translated[8];
        for (GLsizei i = 0; i < n; ++i) {
            if (atts[i] == GL_COLOR)        translated[i] = GL_COLOR_ATTACHMENT0;
            else if (atts[i] == GL_DEPTH)   translated[i] = GL_DEPTH_ATTACHMENT;
            else if (atts[i] == GL_STENCIL) translated[i] = GL_STENCIL_ATTACHMENT;
            else                            translated[i] = atts[i];
        }
        orig(target, n, translated);
        return;
    }
    orig(target, n, atts);
}

void hook_glInvalidateFramebuffer(GLenum target, GLsizei n, const GLenum* atts) {
    translate_invalidate(g_origGlInvalidateFB, target, n, atts);
}

void hook_glDiscardFramebufferEXT(GLenum target, GLsizei n, const GLenum* atts) {
    translate_invalidate(g_origGlDiscardFB, target, n, atts);
}

__eglMustCastToProperFunctionPointerType hook_eglGetProcAddress(const char* name) {
    auto fn = g_origEglGetProcAddress(name);
    if (!fn || !name) return fn;
    if (std::strcmp(name, "glDrawBuffers") == 0) {
        g_origGlDrawBuffers = reinterpret_cast<FnGlDrawBuffers>(fn);
        return reinterpret_cast<__eglMustCastToProperFunctionPointerType>(hook_glDrawBuffers);
    }
    if (std::strcmp(name, "glReadBuffer") == 0) {
        g_origGlReadBuffer = reinterpret_cast<FnGlReadBuffer>(fn);
        return reinterpret_cast<__eglMustCastToProperFunctionPointerType>(hook_glReadBuffer);
    }
    if (std::strcmp(name, "glInvalidateFramebuffer") == 0) {
        g_origGlInvalidateFB = reinterpret_cast<FnGlInvalidateFB>(fn);
        return reinterpret_cast<__eglMustCastToProperFunctionPointerType>(hook_glInvalidateFramebuffer);
    }
    if (std::strcmp(name, "glDiscardFramebufferEXT") == 0) {
        g_origGlDiscardFB = reinterpret_cast<FnGlInvalidateFB>(fn);
        return reinterpret_cast<__eglMustCastToProperFunctionPointerType>(hook_glDiscardFramebufferEXT);
    }
    return fn;
}

EGLBoolean hook_eglSwapBuffers(EGLDisplay dpy, EGLSurface surf) {
    if (surf != g_windowSurface) {
        return g_origEglSwapBuffers(dpy, surf);
    }

    // Inject our IStereoRendering device once GEngine is alive
    if (!g_stereoInjected.load(std::memory_order_acquire)) {
        try_inject_stereo_device();
    }

    EGLContext ctx = eglGetCurrentContext();
    if (!g_oxr.initialized && !g_oxr.failed && ctx != EGL_NO_CONTEXT) {
        init_openxr(dpy, ctx);
    }

    if (!g_oxr.initialized) {
        return g_origEglSwapBuffers(dpy, surf);
    }

    poll_openxr_events();

    if (!g_oxr.sessionRunning) {
        usleep(16000);
        return EGL_TRUE;
    }

    XrFrameWaitInfo fwi{XR_TYPE_FRAME_WAIT_INFO};
    XrFrameState fs{XR_TYPE_FRAME_STATE};
    if (XR_FAILED(xrWaitFrame(g_oxr.session, &fwi, &fs))) {
        return EGL_TRUE;
    }

    XrFrameBeginInfo fbi{XR_TYPE_FRAME_BEGIN_INFO};
    if (XR_FAILED(xrBeginFrame(g_oxr.session, &fbi))) {
        return EGL_TRUE;
    }

    // Query latest 6DoF binocular eye poses + FOVs from OpenXR for both GameThread & TimeWarp
    XrViewLocateInfo vli{XR_TYPE_VIEW_LOCATE_INFO};
    vli.viewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO;
    vli.displayTime = fs.predictedDisplayTime;
    vli.space = g_oxr.localSpace;
    XrViewState vs{XR_TYPE_VIEW_STATE};
    XrView located[2] = {{XR_TYPE_VIEW}, {XR_TYPE_VIEW}};
    uint32_t viewCount = 0;
    pthread_mutex_lock(&g_xrLocateMtx);
    XrResult locRes = xrLocateViews(g_oxr.session, &vli, &vs, 2, &viewCount, located);
    pthread_mutex_unlock(&g_xrLocateMtx);
    bool viewsValid = XR_SUCCEEDED(locRes) &&
                      viewCount == 2 &&
                      (vs.viewStateFlags & XR_VIEW_STATE_ORIENTATION_VALID_BIT) &&
                      (vs.viewStateFlags & XR_VIEW_STATE_POSITION_VALID_BIT);

    XrView submitViews[2] = {located[0], located[1]};
    bool hasSubmittedMeta = false;
    SubmittedPoseFrame submitFrame{};
    if (viewsValid) {
        pthread_mutex_lock(&g_viewsMtx);
        g_sharedViews.lastDisplayTime = fs.predictedDisplayTime;
        if (fs.predictedDisplayPeriod > 0) {
            g_sharedViews.lastDisplayPeriod = fs.predictedDisplayPeriod;
        }
        g_sharedViews.views[0] = located[0];
        g_sharedViews.views[1] = located[1];
        if (!g_sharedViews.valid) {
            g_sharedViews.gameUsedViews[0] = located[0];
            g_sharedViews.gameUsedViews[1] = located[1];
            g_sharedViews.valid = true;
        }
        // Pop the EXACT eye poses that GameThread rendered THIS frame with (FIFO prevents 1-frame TimeWarp race!)
        if (g_sharedViews.qCount > 0) {
            submitFrame = g_sharedViews.poseQueue[g_sharedViews.qHead];
            g_sharedViews.qHead = (g_sharedViews.qHead + 1) % SharedXrViews::kPoseQueueCap;
            g_sharedViews.qCount--;
            g_sharedViews.qPopCount++;
            g_sharedViews.lastSubmitted = submitFrame;
            g_sharedViews.hasLastSubmitted = true;
            submitViews[0] = submitFrame.views[0];
            submitViews[1] = submitFrame.views[1];
            hasSubmittedMeta = true;
        } else if (g_sharedViews.hasLastSubmitted) {
            g_sharedViews.qEmptyCount++;
            submitFrame = g_sharedViews.lastSubmitted;
            submitViews[0] = submitFrame.views[0];
            submitViews[1] = submitFrame.views[1];
            hasSubmittedMeta = true;
        } else {
            g_sharedViews.qEmptyCount++;
            submitViews[0] = g_sharedViews.gameUsedViews[0];
            submitViews[1] = g_sharedViews.gameUsedViews[1];
        }
        pthread_mutex_unlock(&g_viewsMtx);
    }

    if (!g_oxr.quadPlaced || !g_sharedViews.hasOrigin) {
        recenter_all(fs.predictedDisplayTime);
    }

    // Sync Touch Plus input & hotkeys
    sync_touch_plus_to_ue4(fs.predictedDisplayTime);

    // Automatic VR mode switch signaled by Lua (0 = Title/Lobby/Menus -> 2D Cinema, 1 = Battle -> 3D 6DoF VR)
    if ((g_oxr.frameCounter % 10) == 0) {
        FILE* bf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_mode_in_battle.txt", "r");
        if (bf) {
            int inBattle = 0;
            if (std::fscanf(bf, "%d", &inBattle) == 1) {
                bool wantStereo = (inBattle != 0);
                bool curStereo = g_stereoMode.load(std::memory_order_relaxed);
                if (wantStereo != curStereo) {
                    g_stereoRenderedThisFrame.store(false, std::memory_order_relaxed);
                    g_vrVignetteIntensity.store(0.0f, std::memory_order_relaxed);
                    g_stereoSceneTex.store(0, std::memory_order_relaxed);
                    g_lastSceneFmtTex = 0;
                    g_lastSceneFmt = 0;
                    g_staleSceneFrames = 100;
                    g_stereoMode.store(wantStereo, std::memory_order_relaxed);
                    write_vr_ui_cursor_mode(false);
                    std::remove("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ui_cursor_req.txt");
                    if (wantStereo) {
                        // Sync with Lua in case BattleSystem:dispose() reset vr_first_person.txt / vr_spec_cam.txt to 0
                        if (FILE* ff = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_first_person.txt", "r")) {
                            int fpVal = 0;
                            if (std::fscanf(ff, "%d", &fpVal) == 1) {
                                g_vrFirstPerson.store(fpVal != 0, std::memory_order_release);
                            }
                            std::fclose(ff);
                        }
                        if (FILE* sf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_spec_cam.txt", "r")) {
                            int spVal = 0;
                            if (std::fscanf(sf, "%d", &spVal) == 1) {
                                g_vrSpectatorCam.store(spVal != 0, std::memory_order_release);
                            }
                            std::fclose(sf);
                        }
                    } else {
                        write_vr_spectator_cam(false);
                    }
                    recenter_all(fs.predictedDisplayTime);
                    LOGI("=== Auto VR mode -> %s ===",
                         wantStereo ? "3D STEREO 6DoF (BATTLE, HUD HIDDEN)" : "2D CINEMA QUAD (MENUS)");
                }
            }
            std::fclose(bf);
        }
        // Optional runtime comfort vignette preset override (0=Off, 1=Light, 2=Meta Standard [default], 3=Strong)
        if ((g_oxr.frameCounter % 60) == 0) {
            if (FILE* vf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_comfort_vignette.txt", "r")) {
                int vm = 2;
                if (std::fscanf(vf, "%d", &vm) == 1 && vm >= 0 && vm <= 3) {
                    g_vrComfortVignetteMode.store(vm, std::memory_order_relaxed);
                }
                std::fclose(vf);
            }
        }
    }

    // One-shot HUD open/close request from Lua (e.g. auto-showing VR HUD when Tutorial instructions/objectives appear)
    if (g_stereoMode.load(std::memory_order_relaxed) && (g_oxr.frameCounter % 4) == 0) {
        if (FILE* reqf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ui_cursor_req.txt", "r")) {
            int reqVal = -1;
            if (std::fscanf(reqf, "%d", &reqVal) == 1 && (reqVal == 0 || reqVal == 1)) {
                std::fclose(reqf);
                std::remove("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ui_cursor_req.txt");
                bool wantUi = (reqVal != 0);
                if (wantUi != g_vrUiCursorMode.load(std::memory_order_relaxed)) {
                    if (wantUi) {
                        g_oxr.hudQuadPlaced = false;
                    }
                    write_vr_ui_cursor_mode(wantUi);
                    LOGI("[VR_UI] Lua requested fixed HUD -> %s", wantUi ? "SHOWN" : "HIDDEN");
                }
            } else {
                std::fclose(reqf);
                std::remove("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_ui_cursor_req.txt");
            }
        }
        // Track whether any in-battle UE4 menu cursor (Pre-Combat Lobby, Pause, Options, Map, etc.) is active
        if (FILE* mcf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_menu_cursor_active.txt", "r")) {
            int mcVal = 0;
            if (std::fscanf(mcf, "%d", &mcVal) == 1) {
                g_vrMenuCursorActive.store(mcVal != 0, std::memory_order_relaxed);
            }
            std::fclose(mcf);
        }
    } else if (!g_stereoMode.load(std::memory_order_relaxed)) {
        g_vrMenuCursorActive.store(false, std::memory_order_relaxed);
    }

    std::vector<const XrCompositionLayerBaseHeader*> layers;
    XrCompositionLayerQuad quadLayer{XR_TYPE_COMPOSITION_LAYER_QUAD};
    XrCompositionLayerProjection projLayer{XR_TYPE_COMPOSITION_LAYER_PROJECTION};
    XrCompositionLayerProjectionView projViews[2] = {
        {XR_TYPE_COMPOSITION_LAYER_PROJECTION_VIEW},
        {XR_TYPE_COMPOSITION_LAYER_PROJECTION_VIEW}
    };
    // [FF7FS local preservation] Comfort vignette layer (see OxrState::vignetteLayerEnabled)
    XrCompositionLayerSecureContentFB vigSecure{XR_TYPE_COMPOSITION_LAYER_SECURE_CONTENT_FB};
    vigSecure.flags = XR_COMPOSITION_LAYER_SECURE_CONTENT_EXCLUDE_LAYER_BIT_FB;
    XrCompositionLayerProjection vigLayer{XR_TYPE_COMPOSITION_LAYER_PROJECTION};
    XrCompositionLayerProjectionView vigViews[2] = {
        {XR_TYPE_COMPOSITION_LAYER_PROJECTION_VIEW},
        {XR_TYPE_COMPOSITION_LAYER_PROJECTION_VIEW}
    };

    bool useStereo = g_stereoMode.load(std::memory_order_relaxed) &&
                     g_stereoRenderedThisFrame.load(std::memory_order_acquire) &&
                     viewsValid;
    GLuint sceneTex = g_stereoSceneTex.load(std::memory_order_acquire);
    uint64_t sceneSeq = g_stereoSceneSeq.load(std::memory_order_acquire);
    if (sceneSeq != g_lastSeenSceneSeq) {
        g_lastSeenSceneSeq = sceneSeq;
        g_staleSceneFrames = 0;
    } else if (g_staleSceneFrames < 100) {
        ++g_staleSceneFrames;
    }
    bool dualLayer = useStereo && (sceneTex != 0) && (g_staleSceneFrames < 4) && glIsTexture(sceneTex);

    // Query the REAL OpenGL internal format of sceneTex on the GL context thread!
    if (dualLayer && sceneTex != g_lastSceneFmtTex) {
        GLint prevTex = 0, fmt = 0, glW = 0, glH = 0;
        glGetIntegerv(GL_TEXTURE_BINDING_2D, &prevTex);
        glBindTexture(GL_TEXTURE_2D, sceneTex);
        glGetTexLevelParameteriv(GL_TEXTURE_2D, 0, GL_TEXTURE_INTERNAL_FORMAT, &fmt);
        glGetTexLevelParameteriv(GL_TEXTURE_2D, 0, GL_TEXTURE_WIDTH, &glW);
        glGetTexLevelParameteriv(GL_TEXTURE_2D, 0, GL_TEXTURE_HEIGHT, &glH);
        glBindTexture(GL_TEXTURE_2D, static_cast<GLuint>(prevTex));
        g_lastSceneFmtTex = sceneTex;
        g_lastSceneFmt = fmt;
        LOGI("Inspected separate 3D sceneTex=%u on GL thread: gl=%dx%d internalFmt=0x%x",
             sceneTex, glW, glH, fmt);
    }

    static bool s_copyCapOk = true;
    static bool s_copySceneOk = true;

    // [FF7FS local preservation] Unified Right Touch Plus Laser Pointer raycaster for ALL VR menus
    // (2D Cinema Title/Lobby/Briefing/Result + 3D Battle HUD/Pre-Combat/Pause/Options/Tutorial).
    // Falls back seamlessly to headset gaze only if the Right Touch Plus controller is asleep/untracked.
    auto getMenuPointerRay = [&](const XrVector3f& fallbackPos, const XrQuaternionf& fallbackOri,
                                 XrVector3f& outPos, XrVector3f& outDir) {
        if (g_oxr.rightAimSpace != XR_NULL_HANDLE) {
            XrSpaceLocation aimLoc{XR_TYPE_SPACE_LOCATION};
            if (XR_SUCCEEDED(xrLocateSpace(g_oxr.rightAimSpace, g_oxr.localSpace, fs.predictedDisplayTime, &aimLoc)) &&
                (aimLoc.locationFlags & XR_SPACE_LOCATION_POSITION_VALID_BIT) &&
                (aimLoc.locationFlags & XR_SPACE_LOCATION_ORIENTATION_VALID_BIT)) {
                outPos = aimLoc.pose.position;
                const auto& q = aimLoc.pose.orientation;
                outDir = {
                    -2.0f * (q.x * q.z + q.w * q.y),
                    -2.0f * (q.y * q.z - q.w * q.x),
                    -(1.0f - 2.0f * (q.x * q.x + q.y * q.y))
                };
                return;
            }
        }
        outPos = fallbackPos;
        const auto& hq = fallbackOri;
        outDir = {
            -2.0f * (hq.x * hq.z + hq.w * hq.y),
            -2.0f * (hq.y * hq.z - hq.w * hq.x),
            -(1.0f - 2.0f * (hq.x * hq.x + hq.y * hq.y))
        };
    };

    auto updatePointerOnQuad = [&](const XrVector3f& rayPos, const XrVector3f& rayDir,
                                   const XrPosef& qPose, const XrExtent2Df& qSize) {
        if (qSize.width <= 0.05f || qSize.height <= 0.05f) return;
        const auto& q = qPose.orientation;
        // Exact quad basis from orientation quaternion: Forward=(-Z), Right=(+X), Up=(+Y)
        float qFwdX = -2.0f * (q.x * q.z + q.w * q.y);
        float qFwdY = -2.0f * (q.y * q.z - q.w * q.x);
        float qFwdZ = -(1.0f - 2.0f * (q.x * q.x + q.y * q.y));
        float qRgtX =  1.0f - 2.0f * (q.y * q.y + q.z * q.z);
        float qRgtY =  2.0f * (q.x * q.y + q.w * q.z);
        float qRgtZ =  2.0f * (q.x * q.z - q.w * q.y);
        float qUpX  =  2.0f * (q.x * q.y - q.w * q.z);
        float qUpY  =  1.0f - 2.0f * (q.x * q.x + q.z * q.z);
        float qUpZ  =  2.0f * (q.y * q.z + q.w * q.x);

        float denom = rayDir.x * qFwdX + rayDir.y * qFwdY + rayDir.z * qFwdZ;
        if (denom <= 0.12f) return;
        float num = (qPose.position.x - rayPos.x) * qFwdX +
                    (qPose.position.y - rayPos.y) * qFwdY +
                    (qPose.position.z - rayPos.z) * qFwdZ;
        if (num <= 0.05f) return;

        float t = num / denom;
        float relX = (rayPos.x + t * rayDir.x) - qPose.position.x;
        float relY = (rayPos.y + t * rayDir.y) - qPose.position.y;
        float relZ = (rayPos.z + t * rayDir.z) - qPose.position.z;
        float rawU = 0.5f + (relX * qRgtX + relY * qRgtY + relZ * qRgtZ) / qSize.width;
        float rawV = 0.5f - (relX * qUpX  + relY * qUpY  + relZ * qUpZ)  / qSize.height;
        if (rawU < 0.0f) rawU = 0.0f; else if (rawU > 1.0f) rawU = 1.0f;
        if (rawV < 0.0f) rawV = 0.0f; else if (rawV > 1.0f) rawV = 1.0f;

        // Adaptive stabilization filter: cancels hand micro-tremor on small buttons while keeping sweeps snappy
        static bool  s_ptrInit = false;
        static float s_filtU = 0.5f, s_filtV = 0.5f;
        static float s_writtenU = -1.0f, s_writtenV = -1.0f;
        if (!s_ptrInit) {
            s_filtU = rawU;
            s_filtV = rawV;
            s_ptrInit = true;
        } else {
            float du = rawU - s_filtU;
            float dv = rawV - s_filtV;
            float dist = std::sqrt(du * du + dv * dv);
            float alpha = 0.28f + 0.54f * std::min(1.0f, std::max(0.0f, (dist - 0.004f) / 0.022f));
            s_filtU += du * alpha;
            s_filtV += dv * alpha;
        }
        g_hudPointerU.store(s_filtU, std::memory_order_relaxed);
        g_hudPointerV.store(s_filtV, std::memory_order_relaxed);
        if (std::fabs(s_filtU - s_writtenU) > 0.0008f || std::fabs(s_filtV - s_writtenV) > 0.0008f) {
            s_writtenU = s_filtU;
            s_writtenV = s_filtV;
            if (FILE* gf = std::fopen("/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/vr_gaze_uv.txt", "w")) {
                std::fprintf(gf, "%.4f %.4f", s_filtU, s_filtV);
                std::fclose(gf);
            }
        }
    };

    if (fs.shouldRender && g_captureFbo != 0) {
        if (useStereo) {
            // Source texture for the 3D Stereo World: prefer UE4's separate VR render target (pure 3D, zero UI!)
            GLuint stereoSrcTex = dualLayer ? sceneTex : g_captureColor;
            GLint stereoSrcFmt  = dualLayer ? g_lastSceneFmt : GL_RGBA8;
            int32_t srcMaxW = dualLayer ? g_stereoSceneW.load(std::memory_order_relaxed) : g_capW;
            int32_t srcMaxH = dualLayer ? g_stereoSceneH.load(std::memory_order_relaxed) : g_capH;
            if (srcMaxW <= 0) srcMaxW = g_capW;
            if (srcMaxH <= 0) srcMaxH = g_capH;

            int32_t eyeW = g_stereoEyeW.load(std::memory_order_relaxed);
            int32_t eyeH = g_stereoEyeH.load(std::memory_order_relaxed);
            if (eyeW <= 0 || eyeW * 2 > srcMaxW) eyeW = srcMaxW / 2;
            if (eyeH <= 0 || eyeH > srcMaxH)     eyeH = srcMaxH;

            // Recreate eye swapchains dynamically if UE4's stereo viewport size changed
            if (g_oxr.eyeSwap[0].width != eyeW || g_oxr.eyeSwap[0].height != eyeH) {
                LOGI("Resizing OpenXR eye swapchains %dx%d -> %dx%d to match UE4 AdjustViewRect",
                     g_oxr.eyeSwap[0].width, g_oxr.eyeSwap[0].height, eyeW, eyeH);
                destroy_swapchain_set(g_oxr.eyeSwap[0]);
                destroy_swapchain_set(g_oxr.eyeSwap[1]);
                create_swapchain_set(eyeW, eyeH, g_oxr.eyeSwap[0]);
                create_swapchain_set(eyeW, eyeH, g_oxr.eyeSwap[1]);
            }

            // Layer 0: 3D Stereoscopic 6DoF World (XrCompositionLayerProjection)
            bool okEyes = (g_oxr.eyeSwap[0].handle != XR_NULL_HANDLE &&
                           g_oxr.eyeSwap[1].handle != XR_NULL_HANDLE);
            float vigIntensity = g_vrVignetteIntensity.load(std::memory_order_relaxed);
            // [FF7FS local preservation] Vignette in its own capture-excluded layer, at half the eye
            // resolution (soft 10 deg gradient; the compositor filters it up).
            bool vigOwnLayer = g_oxr.vignetteLayerEnabled && vigIntensity > 0.003f;
            int32_t vigW = std::max(1, eyeW / 2);
            int32_t vigH = std::max(1, eyeH / 2);
            if (vigOwnLayer && (g_oxr.vigSwap[0].handle == XR_NULL_HANDLE ||
                                g_oxr.vigSwap[0].width != vigW || g_oxr.vigSwap[0].height != vigH)) {
                destroy_swapchain_set(g_oxr.vigSwap[0]);
                destroy_swapchain_set(g_oxr.vigSwap[1]);
                if (!create_swapchain_set(vigW, vigH, g_oxr.vigSwap[0]) ||
                    !create_swapchain_set(vigW, vigH, g_oxr.vigSwap[1])) {
                    LOGE("Vignette layer swapchains failed; drawing the vignette into the eye images");
                    destroy_swapchain_set(g_oxr.vigSwap[0]);
                    destroy_swapchain_set(g_oxr.vigSwap[1]);
                    g_oxr.vignetteLayerEnabled = false;
                    vigOwnLayer = false;
                } else {
                    LOGI("Vignette layer swapchains %dx%d (excluded from capture)", vigW, vigH);
                }
            }
            for (int eye = 0; okEyes && eye < 2; ++eye) {
                uint32_t imgIdx = 0;
                XrSwapchainImageAcquireInfo acq{XR_TYPE_SWAPCHAIN_IMAGE_ACQUIRE_INFO};
                if (XR_FAILED(xrAcquireSwapchainImage(g_oxr.eyeSwap[eye].handle, &acq, &imgIdx))) {
                    okEyes = false;
                    break;
                }
                XrSwapchainImageWaitInfo wi{XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO};
                wi.timeout = XR_INFINITE_DURATION;
                xrWaitSwapchainImage(g_oxr.eyeSwap[eye].handle, &wi);

                // Copy/convert exact UE4 eye sub-rectangle: Left [0..eyeW, 0..eyeH], Right [eyeW..2*eyeW, 0..eyeH]
                copy_tex_region_to_swapchain(stereoSrcTex, stereoSrcFmt, eye * eyeW, 0, eyeW, eyeH,
                                             g_oxr.eyeSwap[eye], imgIdx,
                                             dualLayer ? &s_copySceneOk : &s_copyCapOk,
                                             dualLayer ? "scene3d" : "cap3d");

                // Meta Quest official optical-angle Comfort Vignette (3D VR Battle ONLY, never in 2D Cinema/Menus!)
                if (vigIntensity > 0.003f && !vigOwnLayer) {
                    draw_vr_comfort_vignette(g_oxr.eyeSwap[eye].fbos[imgIdx], eyeW, eyeH,
                                             submitViews[eye].fov, vigIntensity);
                }

                XrSwapchainImageReleaseInfo rel{XR_TYPE_SWAPCHAIN_IMAGE_RELEASE_INFO};
                xrReleaseSwapchainImage(g_oxr.eyeSwap[eye].handle, &rel);

                projViews[eye].pose = submitViews[eye].pose;
                projViews[eye].fov  = submitViews[eye].fov;
                projViews[eye].subImage.swapchain = g_oxr.eyeSwap[eye].handle;
                projViews[eye].subImage.imageRect = {{0, 0}, {eyeW, eyeH}};
                projViews[eye].subImage.imageArrayIndex = 0;
            }
            if (okEyes) {
                projLayer.layerFlags = 0;
                projLayer.space = g_oxr.localSpace;
                projLayer.viewCount = 2;
                projLayer.views = projViews;
                layers.push_back(reinterpret_cast<const XrCompositionLayerBaseHeader*>(&projLayer));
            }

            // Layer 0b: comfort vignette (same views as Layer 0, below the UI quad as before)
            if (okEyes && vigOwnLayer) {
                bool okVig = true;
                for (int eye = 0; okVig && eye < 2; ++eye) {
                    uint32_t imgIdx = 0;
                    XrSwapchainImageAcquireInfo acq{XR_TYPE_SWAPCHAIN_IMAGE_ACQUIRE_INFO};
                    if (XR_FAILED(xrAcquireSwapchainImage(g_oxr.vigSwap[eye].handle, &acq, &imgIdx))) {
                        okVig = false;
                        break;
                    }
                    XrSwapchainImageWaitInfo wi{XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO};
                    wi.timeout = XR_INFINITE_DURATION;
                    xrWaitSwapchainImage(g_oxr.vigSwap[eye].handle, &wi);
                    draw_vr_comfort_vignette(g_oxr.vigSwap[eye].fbos[imgIdx], vigW, vigH,
                                             submitViews[eye].fov, vigIntensity, true);
                    XrSwapchainImageReleaseInfo rel{XR_TYPE_SWAPCHAIN_IMAGE_RELEASE_INFO};
                    xrReleaseSwapchainImage(g_oxr.vigSwap[eye].handle, &rel);

                    vigViews[eye].pose = submitViews[eye].pose;
                    vigViews[eye].fov  = submitViews[eye].fov;
                    vigViews[eye].subImage.swapchain = g_oxr.vigSwap[eye].handle;
                    vigViews[eye].subImage.imageRect = {{0, 0}, {vigW, vigH}};
                    vigViews[eye].subImage.imageArrayIndex = 0;
                }
                if (okVig) {
                    vigLayer.next = &vigSecure;
                    vigLayer.layerFlags = XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT |
                                          XR_COMPOSITION_LAYER_UNPREMULTIPLIED_ALPHA_BIT;
                    vigLayer.space = g_oxr.localSpace;
                    vigLayer.viewCount = 2;
                    vigLayer.views = vigViews;
                    layers.push_back(reinterpret_cast<const XrCompositionLayerBaseHeader*>(&vigLayer));
                }
            }

            // Layer 1: Flat 2D Transparent UI Overlay — ALWAYS submitted in Battle VR so dynamic interactive
            // prompts (loot box lists, Chocobo Stop icons, open door/chest, crosshair/scope) are NEVER hidden!
            // Lua selectively hides ONLY fixed HUD panels when Left Menu is OFF.
            //  - When Left Menu is ON (hudFixedOpen): anchor the panel fixed at the yaw where user last looked
            //    (slightly lowered -14 cm, does NOT follow head rotation) and raycast headset gaze -> vr_gaze_uv.txt!
            //  - When Left Menu is OFF: keep dynamic UI / reticle / scope centered in viewSpace.
            bool showUiLayer = dualLayer && okEyes;
            bool hudFixedOpen = g_vrUiCursorMode.load(std::memory_order_relaxed);
            if (showUiLayer) {
                uint32_t imgIdx = 0;
                XrSwapchainImageAcquireInfo acq{XR_TYPE_SWAPCHAIN_IMAGE_ACQUIRE_INFO};
                if (XR_SUCCEEDED(xrAcquireSwapchainImage(g_oxr.quadSwap.handle, &acq, &imgIdx))) {
                    XrSwapchainImageWaitInfo wi{XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO};
                    wi.timeout = XR_INFINITE_DURATION;
                    xrWaitSwapchainImage(g_oxr.quadSwap.handle, &wi);

                    copy_tex_region_to_swapchain(g_captureColor, GL_RGBA8, 0, 0, kTargetWidth, kTargetHeight,
                                                 g_oxr.quadSwap, imgIdx, &s_copyCapOk, "ui2d");

                    XrSwapchainImageReleaseInfo rel{XR_TYPE_SWAPCHAIN_IMAGE_RELEASE_INFO};
                    xrReleaseSwapchainImage(g_oxr.quadSwap.handle, &rel);

                    constexpr float kHudDist   = 1.80f;
                    constexpr float kHudWidth  = 1.96f;
                    constexpr float kHudHeight = 0.882f;

                    quadLayer.layerFlags = XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT;
                    quadLayer.eyeVisibility = XR_EYE_VISIBILITY_BOTH;
                    quadLayer.subImage.swapchain = g_oxr.quadSwap.handle;
                    quadLayer.subImage.imageRect = {{0, 0}, {kTargetWidth, kTargetHeight}};
                    quadLayer.subImage.imageArrayIndex = 0;
                    quadLayer.size = {kHudWidth, kHudHeight};

                    if (hudFixedOpen && viewsValid) {
                        const auto& p0 = located[0].pose.position;
                        const auto& p1 = located[1].pose.position;
                        XrVector3f headPos = { 0.5f * (p0.x + p1.x), 0.5f * (p0.y + p1.y), 0.5f * (p0.z + p1.z) };
                        const auto& hq = located[0].pose.orientation;

                        // Headset center gaze direction in OpenXR localSpace
                        float gx = -2.0f * (hq.x * hq.z + hq.w * hq.y);
                        float gy = -2.0f * (hq.y * hq.z - hq.w * hq.x);
                        float gz = -(1.0f - 2.0f * (hq.x * hq.x + hq.y * hq.y));

                        if (!g_oxr.hudQuadPlaced) {
                            // Free 3D spawn wherever user is looking (up, down, left, right) with ZERO roll ("sem entortar")!
                            g_oxr.hudQuadYaw = std::atan2(-gx, -gz);
                            float cyClamped = gy;
                            if (cyClamped >  0.90f) cyClamped =  0.90f;
                            if (cyClamped < -0.90f) cyClamped = -0.90f;
                            // Slight -3.5 deg comfortable downward offset relative to gaze center
                            float pRad = std::asin(cyClamped) - 0.06f;
                            if (pRad >  1.15f) pRad =  1.15f;
                            if (pRad < -1.15f) pRad = -1.15f;
                            g_oxr.hudQuadPitch = pRad;
                            g_oxr.hudQuadPlaced = true;
                        }

                        float hy = g_oxr.hudQuadYaw;
                        float hp = g_oxr.hudQuadPitch;
                        float sy = std::sin(hy), cy = std::cos(hy);
                        float sp = std::sin(hp), cp = std::cos(hp);
                        float sy2 = std::sin(hy * 0.5f), cy2 = std::cos(hy * 0.5f);
                        float sp2 = std::sin(hp * 0.5f), cp2 = std::cos(hp * 0.5f);

                        // Zero-roll upright basis (q = qYaw * qPitch)
                        float hudFwdX = -sy * cp, hudFwdY = sp, hudFwdZ = -cy * cp;

                        quadLayer.space = g_oxr.localSpace;
                        quadLayer.pose.orientation = {
                             cy2 * sp2,
                             sy2 * cp2,
                            -sy2 * sp2,
                             cy2 * cp2
                        };
                        quadLayer.pose.position = {
                            headPos.x + hudFwdX * kHudDist,
                            headPos.y + hudFwdY * kHudDist,
                            headPos.z + hudFwdZ * kHudDist
                        };

                        // Intersect Right Touch Plus laser ray (or head gaze fallback) with anchored HUD quad -> (u, v)
                        XrVector3f rayPos{}, rayDir{};
                        getMenuPointerRay(headPos, hq, rayPos, rayDir);
                        updatePointerOnQuad(rayPos, rayDir, quadLayer.pose, quadLayer.size);
                    } else {
                        g_oxr.hudQuadPlaced = false;
                        // During gun ADS zoom (LT held, menu closed): anchor Layer 1 (red reticle / scope) in
                        // localSpace at the EXACT adsHeadBaseOri used by Layer 0's 3D gun/scope camera!
                        // That way the red reticle NEVER follows your head — it stays 100% locked to the gun!
                        bool adsActiveNow = g_vrAdsLeftAim.load(std::memory_order_acquire);
                        bool adsBaseValid = false;
                        XrQuaternionf adsBaseQ = {0.0f, 0.0f, 0.0f, 1.0f};
                        if (adsActiveNow && viewsValid) {
                            if (hasSubmittedMeta) {
                                adsBaseValid = submitFrame.adsBaseValid;
                                adsBaseQ = submitFrame.adsBaseOri;
                            } else {
                                pthread_mutex_lock(&g_viewsMtx);
                                adsBaseValid = g_sharedViews.adsHeadBaseValid;
                                adsBaseQ = g_sharedViews.adsHeadBaseOri;
                                pthread_mutex_unlock(&g_viewsMtx);
                            }
                        }
                        if (adsActiveNow && adsBaseValid && viewsValid) {
                            const auto& p0 = submitViews[0].pose.position;
                            const auto& p1 = submitViews[1].pose.position;
                            XrVector3f headPos = { 0.5f * (p0.x + p1.x), 0.5f * (p0.y + p1.y), 0.5f * (p0.z + p1.z) };
                            float fx = -2.0f * (adsBaseQ.x * adsBaseQ.z + adsBaseQ.w * adsBaseQ.y);
                            float fy = -2.0f * (adsBaseQ.y * adsBaseQ.z - adsBaseQ.w * adsBaseQ.x);
                            float fz = -(1.0f - 2.0f * (adsBaseQ.x * adsBaseQ.x + adsBaseQ.y * adsBaseQ.y));
                            quadLayer.space = g_oxr.localSpace;
                            quadLayer.pose.orientation = adsBaseQ;
                            quadLayer.pose.position = {
                                headPos.x + fx * kHudDist,
                                headPos.y + fy * kHudDist,
                                headPos.z + fz * kHudDist
                            };
                        } else if (viewsValid) {
                            // Normal hip-fire / combat (menu closed, not in ADS): anchor Layer 1 (gun reticle & dynamic
                            // world prompts) in localSpace using the EXACT same frame's originYaw & gamePitch as Layer 0!
                            float origYawSnap = 0.0f;
                            float gamePitchSnap = 0.0f;
                            if (hasSubmittedMeta) {
                                origYawSnap = submitFrame.originYaw;
                                gamePitchSnap = submitFrame.gamePitch;
                            } else {
                                pthread_mutex_lock(&g_viewsMtx);
                                origYawSnap = g_sharedViews.originYaw;
                                pthread_mutex_unlock(&g_viewsMtx);
                                gamePitchSnap = g_fpLastGamePitch.load(std::memory_order_relaxed);
                            }

                            const auto& p0 = submitViews[0].pose.position;
                            const auto& p1 = submitViews[1].pose.position;
                            XrVector3f headPos = { 0.5f * (p0.x + p1.x), 0.5f * (p0.y + p1.y), 0.5f * (p0.z + p1.z) };
                            bool fpNow = g_vrFirstPerson.load(std::memory_order_relaxed);
                            float hy = origYawSnap;
                            float hp = fpNow ? (gamePitchSnap * kDegToRad) : 0.0f;
                            float sy = std::sin(hy), cy = std::cos(hy);
                            float sp = std::sin(hp), cp = std::cos(hp);
                            float sy2 = std::sin(hy * 0.5f), cy2 = std::cos(hy * 0.5f);
                            float sp2 = std::sin(hp * 0.5f), cp2 = std::cos(hp * 0.5f);
                            float fx = -sy * cp, fy = sp, fz = -cy * cp;

                            quadLayer.space = g_oxr.localSpace;
                            quadLayer.pose.orientation = {
                                 cy2 * sp2,
                                 sy2 * cp2,
                                -sy2 * sp2,
                                 cy2 * cp2
                            };
                            quadLayer.pose.position = {
                                headPos.x + fx * kHudDist,
                                headPos.y + fy * kHudDist,
                                headPos.z + fz * kHudDist
                            };
                            // Also drive Right Touch Plus laser pointer whenever any in-battle menu cursor
                            // (Pre-Combat Waiting Lobby, Pause, Options, Map, Style picker, etc.) is active!
                            if (g_vrMenuCursorActive.load(std::memory_order_relaxed)) {
                                XrVector3f rayPos{}, rayDir{};
                                getMenuPointerRay(headPos, located[0].pose.orientation, rayPos, rayDir);
                                updatePointerOnQuad(rayPos, rayDir, quadLayer.pose, quadLayer.size);
                            }
                        } else {
                            quadLayer.space = g_oxr.viewSpace;
                            quadLayer.pose = {{0.0f, 0.0f, 0.0f, 1.0f}, {0.0f, 0.0f, -kHudDist}};
                        }
                    }
                    layers.push_back(reinterpret_cast<const XrCompositionLayerBaseHeader*>(&quadLayer));
                }
            }
        } else {
            uint32_t imgIdx = 0;
            XrSwapchainImageAcquireInfo acq{XR_TYPE_SWAPCHAIN_IMAGE_ACQUIRE_INFO};
            if (XR_SUCCEEDED(xrAcquireSwapchainImage(g_oxr.quadSwap.handle, &acq, &imgIdx))) {
                XrSwapchainImageWaitInfo wi{XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO};
                wi.timeout = XR_INFINITE_DURATION;
                xrWaitSwapchainImage(g_oxr.quadSwap.handle, &wi);

                copy_tex_region_to_swapchain(g_captureColor, GL_RGBA8, 0, 0, kTargetWidth, kTargetHeight,
                                             g_oxr.quadSwap, imgIdx, &s_copyCapOk, "cinema2d");

                XrSwapchainImageReleaseInfo rel{XR_TYPE_SWAPCHAIN_IMAGE_RELEASE_INFO};
                xrReleaseSwapchainImage(g_oxr.quadSwap.handle, &rel);

                quadLayer.layerFlags = 0;
                quadLayer.space = g_oxr.localSpace;
                quadLayer.eyeVisibility = XR_EYE_VISIBILITY_BOTH;
                quadLayer.subImage.swapchain = g_oxr.quadSwap.handle;
                quadLayer.subImage.imageRect = {{0, 0}, {kTargetWidth, kTargetHeight}};
                quadLayer.subImage.imageArrayIndex = 0;
                quadLayer.pose = g_oxr.quadPose;
                quadLayer.size = g_oxr.quadSize;
                layers.push_back(reinterpret_cast<const XrCompositionLayerBaseHeader*>(&quadLayer));

                // Raycast Right Touch Plus laser pointer (with head gaze fallback) onto the 2D Cinema quad
                // so Title, Lobby, Shop, Garage, Friends, Briefing & Result ALL share unified hand-laser aiming!
                if (viewsValid && g_oxr.sessionState == XR_SESSION_STATE_FOCUSED &&
                    g_oxr.quadSize.width > 0.1f && g_oxr.quadSize.height > 0.1f) {
                    const auto& p0 = located[0].pose.position;
                    const auto& p1 = located[1].pose.position;
                    XrVector3f headPos = { 0.5f * (p0.x + p1.x), 0.5f * (p0.y + p1.y), 0.5f * (p0.z + p1.z) };
                    XrVector3f rayPos{}, rayDir{};
                    getMenuPointerRay(headPos, located[0].pose.orientation, rayPos, rayDir);
                    updatePointerOnQuad(rayPos, rayDir, g_oxr.quadPose, g_oxr.quadSize);
                }
            }
        }
    }

    // Clear g_captureFbo to transparent (0,0,0,0) ON THE REAL GL CONTEXT THREAD right after presenting,
    // so next frame's Slate 2D menus/HUD start with a sparkling-clean transparent background (zero black
    // box and zero cursor trails)!
    if (g_stereoMode.load(std::memory_order_relaxed) && g_captureFbo != 0) {
        sample_hud_pointer_element();
        clear_capture_fbo_transparent();
    }

    // Flush Adreno GLES command stream before xrEndFrame so Meta's TimeWarp compositor never races
    // against queued eye swapchain blits!
    glFlush();

    XrFrameEndInfo fei{XR_TYPE_FRAME_END_INFO};
    fei.displayTime = fs.predictedDisplayTime;
    fei.environmentBlendMode = XR_ENVIRONMENT_BLEND_MODE_OPAQUE;
    fei.layerCount = static_cast<uint32_t>(layers.size());
    fei.layers = layers.empty() ? nullptr : layers.data();
    xrEndFrame(g_oxr.session, &fei);

    if ((++g_oxr.frameCounter % 300) == 1) {
        bool uiCur = g_vrUiCursorMode.load(std::memory_order_relaxed);
        bool fpNow = g_vrFirstPerson.load(std::memory_order_relaxed);
        uint32_t qPop = 0, qDrop = 0, qEmpty = 0;
        int qNow = 0;
        pthread_mutex_lock(&g_viewsMtx);
        qPop = g_sharedViews.qPopCount;
        qDrop = g_sharedViews.qDropCount;
        qEmpty = g_sharedViews.qEmptyCount;
        qNow = g_sharedViews.qCount;
        g_sharedViews.qPopCount = 0;
        g_sharedViews.qDropCount = 0;
        g_sharedViews.qEmptyCount = 0;
        pthread_mutex_unlock(&g_viewsMtx);
        LOGI("OpenXR frame #%llu mode=%s fp=%d stereoInj=%d layers=%zu sceneTex=%u fmt=0x%x state=%d q(pop=%u drop=%u empty=%u now=%d)",
             static_cast<unsigned long long>(g_oxr.frameCounter),
             dualLayer ? (uiCur ? "STEREO_6DOF+UI_CURSOR" : "STEREO_6DOF_CLEAN")
                       : (useStereo ? "STEREO_6DOF" : "QUAD_2D"),
             fpNow ? 1 : 0,
             g_stereoInjected.load(std::memory_order_relaxed) ? 1 : 0,
             layers.size(), static_cast<unsigned>(sceneTex), g_lastSceneFmt,
             static_cast<int>(g_oxr.sessionState),
             qPop, qDrop, qEmpty, qNow);
    }

    return EGL_TRUE;
}

bool hook_AnalogCursor_HandleAnalogInputEvent(void* self, void* slateApp, const void* analogEvent) {
    // [FF7FS local preservation] Unified VR Right Touch Plus Laser Pointer across ALL menus
    // (2D Cinema Title/Lobby/Briefing/Result + 3D Battle HUD/Pre-Combat/Pause/Options):
    //  - Forward ONLY Gamepad_RightY to FStAnalogCursor so Right Stick vertical still smoothly scrolls
    //    ScrollBox / ListView / Chat / Friends / Shop / Options under the laser cursor.
    //  - Block LeftX, LeftY, RightX from moving the UI cursor so directional sticks NEVER fight the
    //    Right Touch Plus hand-laser pointer (and character movement/camera stay 100% free in Battle!).
    if (analogEvent && g_ue4Base) {
        uint64_t evKey = *reinterpret_cast<const uint64_t*>(static_cast<const uint8_t*>(analogEvent) + 0x18);
        uint64_t rightYKey = *reinterpret_cast<const uint64_t*>(g_ue4Base + kRvaKeyGamepadRightY);
        if (evKey == rightYKey && !g_vrMateriaAimHeld.load(std::memory_order_relaxed)) {
            return g_origAnalogCursorHandleAnalog
                       ? g_origAnalogCursorHandleAnalog(self, slateApp, analogEvent)
                       : false;
        }
    }
    return false;
}

// [FF7FS local preservation] Battle HUD open (Left Menu, gamepad-mouse mode): the game's FStAnalogCursor
// turns gamepad A into a click and consumes it, so the character could not jump. With the laser off any
// visible HUD element, gamepad keys skip the cursor and reach the game (A jumps); on an element, A clicks.
// A key up always follows its key down, so a click never stays pressed.
bool hud_keys_pass_to_game() {
    return g_stereoMode.load(std::memory_order_relaxed) && g_vrUiCursorMode.load(std::memory_order_relaxed) &&
           !g_hudPointerOnElement.load(std::memory_order_relaxed);
}

bool hook_AnalogCursor_HandleKeyDownEvent(void* self, void* slateApp, const void* keyEvent) {
    if (hud_keys_pass_to_game() || !g_origAnalogCursorHandleKeyDown) return false;
    bool handled = g_origAnalogCursorHandleKeyDown(self, slateApp, keyEvent);
    if (handled) g_hudKeyDownToCursor = true;
    return handled;
}

bool hook_AnalogCursor_HandleKeyUpEvent(void* self, void* slateApp, const void* keyEvent) {
    if (!g_origAnalogCursorHandleKeyUp) return false;
    if (g_hudKeyDownToCursor) {
        g_hudKeyDownToCursor = false;
        return g_origAnalogCursorHandleKeyUp(self, slateApp, keyEvent);
    }
    if (hud_keys_pass_to_game()) return false;
    return g_origAnalogCursorHandleKeyUp(self, slateApp, keyEvent);
}

// ---------------------------------------------------------------------------
// [FF7FS local preservation] Game audio recorder (settings.ini [VR] record_game_audio, default off).
// While a capture-excluded layer is on screen (the comfort vignette, hide_vignette_in_recordings),
// Horizon OS drops the app's audio from its own video recording (log: "WarpSwap: hasInhibitedLayer = 1"
// -> "setInhibitAudioCapture: Inhibit audio capture"). This keeps an in-process copy of exactly what
// UE4's AudioMixer hands to OpenSL ES (read-only: buffers are copied, never changed) in
// Android/data/<pkg>/files/ff7fs_recordings/game-audio-<local time>.wav (+ .json with the start time),
// for tools/quest_video_audio.py to put back into the Quest video. Stalls (game paused) are filled with
// silence so the file keeps wall-clock time. Off: slCreateEngine is not hooked at all.
// ---------------------------------------------------------------------------

using FnSlCreateEngine      = SLresult (*)(SLObjectItf*, SLuint32, const SLEngineOption*, SLuint32,
                                           const SLInterfaceID*, const SLboolean*);
using FnSlObjGetInterface   = SLresult (*)(SLObjectItf, const SLInterfaceID, void*);
using FnSlCreateAudioPlayer = SLresult (*)(SLEngineItf, SLObjectItf*, SLDataSource*, SLDataSink*, SLuint32,
                                           const SLInterfaceID*, const SLboolean*);
using FnSlBqEnqueue         = SLresult (*)(SLBufferQueueItf, const void*, SLuint32);

FnSlCreateEngine      g_origSlCreateEngine      = nullptr;
FnSlObjGetInterface   g_origSlObjGetInterface   = nullptr;
FnSlCreateAudioPlayer g_origSlCreateAudioPlayer = nullptr;
FnSlBqEnqueue         g_origSlBqEnqueue         = nullptr;

std::atomic<SLObjectItf>      g_ue4SlEngineObj{nullptr};
std::atomic<SLEngineItf>      g_ue4SlEngineItf{nullptr};
std::atomic<SLObjectItf>      g_ue4SlPlayerObj{nullptr};
std::atomic<SLBufferQueueItf> g_ue4SlPlayerBq{nullptr};

constexpr const char* kRecDirExternal =
    "/storage/emulated/0/Android/data/com.square_enix.android_googleplay.ff7fsww/files/ff7fs_recordings";
constexpr const char* kRecDirInternal =
    "/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/ff7fs/recordings";

struct GameAudioRecorder {
    std::atomic<bool> formatSet{false};
    std::atomic<bool> active{false};
    uint32_t channels = 0;
    uint32_t sampleRate = 0;
    uint32_t bytesPerSample = 0;
    uint32_t frameBytes = 0;
    bool isFloat = false;
    std::vector<uint8_t> ring;
    std::atomic<uint64_t> wpos{0};
    std::atomic<uint64_t> rpos{0};
    std::atomic<uint64_t> droppedBytes{0};
    std::atomic<int64_t> firstPushNs{0};
    std::atomic<int64_t> lastPushNs{0};
} g_rec;

int64_t clock_ns(clockid_t clk) {
    timespec ts{};
    clock_gettime(clk, &ts);
    return static_cast<int64_t>(ts.tv_sec) * 1000000000LL + ts.tv_nsec;
}

// OpenSL callback thread: copy only, never block.
void rec_push(const void* data, uint32_t size) {
    if (!g_rec.active.load(std::memory_order_acquire) || data == nullptr || size == 0) return;
    int64_t now = clock_ns(CLOCK_MONOTONIC);
    int64_t unset = 0;
    g_rec.firstPushNs.compare_exchange_strong(unset, now, std::memory_order_acq_rel);
    g_rec.lastPushNs.store(now, std::memory_order_release);
    const size_t ringSize = g_rec.ring.size();
    uint64_t w = g_rec.wpos.load(std::memory_order_relaxed);
    uint64_t r = g_rec.rpos.load(std::memory_order_acquire);
    if (ringSize - static_cast<size_t>(w - r) < size) {
        g_rec.droppedBytes.fetch_add(size, std::memory_order_relaxed);  // written back as silence
        return;
    }
    size_t off = static_cast<size_t>(w % ringSize);
    size_t first = std::min<size_t>(size, ringSize - off);
    std::memcpy(g_rec.ring.data() + off, data, first);
    if (first < size) std::memcpy(g_rec.ring.data(), static_cast<const uint8_t*>(data) + first, size - first);
    g_rec.wpos.store(w + size, std::memory_order_release);
}

void rec_write_wav_header(FILE* f, uint64_t dataBytes) {
    const uint32_t data32 = static_cast<uint32_t>(std::min<uint64_t>(dataBytes, 0xFFFFFFFFull - 36));
    const uint16_t fmtTag = g_rec.isFloat ? 3 : 1;  // WAVE_FORMAT_IEEE_FLOAT / WAVE_FORMAT_PCM
    const uint16_t ch = static_cast<uint16_t>(g_rec.channels);
    const uint32_t rate = g_rec.sampleRate;
    const uint32_t byteRate = rate * g_rec.frameBytes;
    const uint16_t align = static_cast<uint16_t>(g_rec.frameBytes);
    const uint16_t bits = static_cast<uint16_t>(g_rec.bytesPerSample * 8);
    const uint32_t riff = data32 + 36;
    const uint32_t fmtLen = 16;
    std::fseek(f, 0, SEEK_SET);
    std::fwrite("RIFF", 1, 4, f);  std::fwrite(&riff, 4, 1, f);
    std::fwrite("WAVEfmt ", 1, 8, f); std::fwrite(&fmtLen, 4, 1, f);
    std::fwrite(&fmtTag, 2, 1, f); std::fwrite(&ch, 2, 1, f);
    std::fwrite(&rate, 4, 1, f);   std::fwrite(&byteRate, 4, 1, f);
    std::fwrite(&align, 2, 1, f);  std::fwrite(&bits, 2, 1, f);
    std::fwrite("data", 1, 4, f);  std::fwrite(&data32, 4, 1, f);
}

void mkdirs(const char* path) {
    char tmp[512];
    std::snprintf(tmp, sizeof(tmp), "%s", path);
    for (char* p = tmp + 1; *p; ++p) {
        if (*p == '/') {
            *p = '\0';
            mkdir(tmp, 0771);
            *p = '/';
        }
    }
    mkdir(tmp, 0771);
}

// settings.ini [VR] game_audio_max_mb: game-audio-*.wav kept on the headset before the oldest go.
uint64_t g_recMaxBytes = 4096ull << 20;

// Deletes the oldest game-audio-*.wav (+ .json) in dir until they fit in g_recMaxBytes. Only files
// this recorder writes are touched; names sort by their start time.
void rec_prune(const char* dir) {
    DIR* d = opendir(dir);
    if (!d) return;
    std::vector<std::pair<std::string, uint64_t>> wavs;
    uint64_t total = 0;
    while (dirent* e = readdir(d)) {
        const char* n = e->d_name;
        size_t len = std::strlen(n);
        if (std::strncmp(n, "game-audio-", 11) != 0 || len < 15 || std::strcmp(n + len - 4, ".wav") != 0) continue;
        std::string path = std::string(dir) + "/" + n;
        struct stat st{};
        if (stat(path.c_str(), &st) != 0) continue;
        wavs.emplace_back(path, static_cast<uint64_t>(st.st_size));
        total += static_cast<uint64_t>(st.st_size);
    }
    closedir(d);
    std::sort(wavs.begin(), wavs.end());
    for (const auto& w : wavs) {
        if (total <= g_recMaxBytes) break;
        std::string json = w.first.substr(0, w.first.size() - 4) + ".json";
        if (std::remove(w.first.c_str()) == 0) {
            std::remove(json.c_str());
            total -= w.second;
            LOGI("Game audio recorder: deleted old %s (%llu MB) to stay under %llu MB", w.first.c_str(),
                 static_cast<unsigned long long>(w.second >> 20),
                 static_cast<unsigned long long>(g_recMaxBytes >> 20));
        }
    }
}

void* rec_writer_thread(void*) {
    while (g_rec.firstPushNs.load(std::memory_order_acquire) == 0) usleep(20000);
    rec_prune(kRecDirExternal);
    rec_prune(kRecDirInternal);
    const int64_t t0 = g_rec.firstPushNs.load(std::memory_order_acquire);
    const int64_t startEpochMs = (clock_ns(CLOCK_REALTIME) - (clock_ns(CLOCK_MONOTONIC) - t0)) / 1000000LL;

    time_t startSec = static_cast<time_t>(startEpochMs / 1000);
    tm lt{};
    localtime_r(&startSec, &lt);
    char stamp[32];
    std::strftime(stamp, sizeof(stamp), "%Y%m%d-%H%M%S", &lt);

    FILE* f = nullptr;
    char wavPath[512], jsonPath[512];
    for (const char* dir : {kRecDirExternal, kRecDirInternal}) {
        mkdirs(dir);
        std::snprintf(wavPath, sizeof(wavPath), "%s/game-audio-%s.wav", dir, stamp);
        std::snprintf(jsonPath, sizeof(jsonPath), "%s/game-audio-%s.json", dir, stamp);
        f = std::fopen(wavPath, "wb");
        if (f) break;
    }
    if (!f) {
        LOGE("Game audio recorder: cannot create a WAV file; recording disabled");
        g_rec.active.store(false, std::memory_order_release);
        return nullptr;
    }
    if (FILE* jf = std::fopen(jsonPath, "w")) {
        std::fprintf(jf, "{\"version\": 1, \"start_epoch_ms\": %lld, \"sample_rate\": %u, \"channels\": %u, "
                         "\"bits\": %u, \"float\": %s, \"pid\": %d}\n",
                     static_cast<long long>(startEpochMs), g_rec.sampleRate, g_rec.channels,
                     g_rec.bytesPerSample * 8, g_rec.isFloat ? "true" : "false", static_cast<int>(getpid()));
        std::fclose(jf);
    }
    rec_write_wav_header(f, 0);
    LOGI("Game audio recorder: %s (%u Hz, %u ch, %u-bit %s)", wavPath, g_rec.sampleRate, g_rec.channels,
         g_rec.bytesPerSample * 8, g_rec.isFloat ? "float" : "PCM");

    std::vector<uint8_t> chunk(65536);
    std::vector<uint8_t> zeros(65536, 0);
    const size_t ringSize = g_rec.ring.size();
    uint64_t bytesWritten = 0;
    int64_t flowDeficit = 0;   // frames the file trails wall-clock while audio flows (device buffering)
    bool haveFlowDeficit = false;
    int64_t lastHeaderNs = clock_ns(CLOCK_MONOTONIC);
    auto writeSilence = [&](uint64_t bytes) {
        while (bytes > 0) {
            size_t n = static_cast<size_t>(std::min<uint64_t>(bytes, zeros.size()));
            std::fwrite(zeros.data(), 1, n, f);
            bytes -= n;
            bytesWritten += n;
        }
    };

    for (;;) {
        usleep(40000);
        uint64_t w = g_rec.wpos.load(std::memory_order_acquire);
        uint64_t r = g_rec.rpos.load(std::memory_order_relaxed);
        bool gotData = (w != r);
        while (r < w) {
            size_t n = static_cast<size_t>(std::min<uint64_t>(w - r, chunk.size()));
            size_t off = static_cast<size_t>(r % ringSize);
            size_t first = std::min(n, ringSize - off);
            std::memcpy(chunk.data(), g_rec.ring.data() + off, first);
            if (first < n) std::memcpy(chunk.data() + first, g_rec.ring.data(), n - first);
            std::fwrite(chunk.data(), 1, n, f);
            r += n;
            bytesWritten += n;
            g_rec.rpos.store(r, std::memory_order_release);
        }
        uint64_t dropped = g_rec.droppedBytes.exchange(0, std::memory_order_relaxed);
        if (dropped > 0) {
            writeSilence(dropped - dropped % g_rec.frameBytes);
            LOGW("Game audio recorder: ring full, %llu bytes written as silence",
                 static_cast<unsigned long long>(dropped));
        }

        int64_t now = clock_ns(CLOCK_MONOTONIC);
        int64_t elapsedFrames = (now - t0) / 1000 * static_cast<int64_t>(g_rec.sampleRate) / 1000000;
        int64_t deficit = elapsedFrames - static_cast<int64_t>(bytesWritten / g_rec.frameBytes);
        if (gotData) {
            flowDeficit = deficit;
            haveFlowDeficit = true;
        } else if (haveFlowDeficit && now - g_rec.lastPushNs.load(std::memory_order_acquire) > 200000000LL) {
            int64_t pad = deficit - flowDeficit;
            if (pad > 0) writeSilence(static_cast<uint64_t>(pad) * g_rec.frameBytes);
        }

        if (now - lastHeaderNs > 2000000000LL) {
            lastHeaderNs = now;
            rec_write_wav_header(f, bytesWritten);
            std::fseek(f, 0, SEEK_END);
            std::fflush(f);
        }
    }
    return nullptr;
}

std::atomic<bool> g_recStarted{false};

void rec_start() {
    if (!g_rec.formatSet.load(std::memory_order_acquire)) return;
    bool expected = false;
    if (!g_recStarted.compare_exchange_strong(expected, true, std::memory_order_acq_rel)) return;
    // ~4 s ring: plenty for a writer that drains every 40 ms. Allocated before rec_push may run.
    size_t ringSize = static_cast<size_t>(g_rec.sampleRate) * g_rec.frameBytes * 4;
    ringSize -= ringSize % g_rec.frameBytes;
    g_rec.ring.assign(ringSize, 0);
    pthread_t th{};
    if (pthread_create(&th, nullptr, rec_writer_thread, nullptr) == 0) {
        pthread_detach(th);
        g_rec.active.store(true, std::memory_order_release);
    } else {
        LOGE("Game audio recorder: writer thread failed");
    }
}

bool sl_iid_equals(SLInterfaceID a, SLInterfaceID b) {
    return a == b || (a != nullptr && b != nullptr && std::memcmp(a, b, sizeof(*a)) == 0);
}

// libOpenSLES interface tables are shared, read-only structs: patch one function slot in place.
template <typename Fn>
bool patch_sl_slot(const void* slotAddr, Fn replacement, Fn* outOrig) {
    auto** slot = reinterpret_cast<void**>(const_cast<void*>(slotAddr));
    if (*slot == reinterpret_cast<void*>(replacement)) return true;
    if (*outOrig != nullptr && *slot != reinterpret_cast<void*>(*outOrig)) {
        LOGW("OpenSL slot %p holds an unexpected function; not hooked", slotAddr);
        return false;
    }
    long pageSize = sysconf(_SC_PAGESIZE);
    uintptr_t page = reinterpret_cast<uintptr_t>(slot) & ~(static_cast<uintptr_t>(pageSize) - 1);
    if (mprotect(reinterpret_cast<void*>(page), static_cast<size_t>(pageSize), PROT_READ | PROT_WRITE) != 0) {
        LOGE("mprotect RW failed for OpenSL slot %p", slotAddr);
        return false;
    }
    if (*outOrig == nullptr) *outOrig = reinterpret_cast<Fn>(*slot);
    *slot = reinterpret_cast<void*>(replacement);
    return true;
}

SLresult hook_slBqEnqueue(SLBufferQueueItf self, const void* buffer, SLuint32 size) {
    if (self == g_ue4SlPlayerBq.load(std::memory_order_acquire)) rec_push(buffer, size);
    return g_origSlBqEnqueue(self, buffer, size);
}

SLresult hook_slCreateAudioPlayer(SLEngineItf self, SLObjectItf* pPlayer, SLDataSource* src, SLDataSink* snk,
                                  SLuint32 numItf, const SLInterfaceID* ids, const SLboolean* req) {
    SLresult res = g_origSlCreateAudioPlayer(self, pPlayer, src, snk, numItf, ids, req);
    if (res != SL_RESULT_SUCCESS || pPlayer == nullptr || *pPlayer == nullptr ||
        self != g_ue4SlEngineItf.load(std::memory_order_acquire) || src == nullptr || src->pFormat == nullptr) {
        return res;
    }
    uint32_t ch = 0, rate = 0, bytes = 0;
    bool isFloat = false;
    SLuint32 type = *static_cast<const SLuint32*>(src->pFormat);
    if (type == SL_DATAFORMAT_PCM) {
        auto* p = static_cast<const SLDataFormat_PCM*>(src->pFormat);
        ch = p->numChannels; rate = p->samplesPerSec / 1000; bytes = p->containerSize / 8;
    } else if (type == SL_ANDROID_DATAFORMAT_PCM_EX) {
        auto* p = static_cast<const SLAndroidDataFormat_PCM_EX*>(src->pFormat);
        ch = p->numChannels; rate = p->sampleRate / 1000; bytes = p->containerSize / 8;
        isFloat = (p->representation == SL_ANDROID_PCM_REPRESENTATION_FLOAT);
    }
    if (ch == 0 || ch > 8 || rate < 8000 || (bytes != 2 && bytes != 4)) {
        LOGW("Game audio recorder: unsupported OpenSL format type=0x%x ch=%u rate=%u bytes=%u",
             static_cast<unsigned>(type), ch, rate, bytes);
        return res;
    }
    if (g_rec.formatSet.load(std::memory_order_acquire)) {
        if (ch != g_rec.channels || rate != g_rec.sampleRate || bytes != g_rec.bytesPerSample ||
            isFloat != g_rec.isFloat) {
            LOGW("Game audio recorder: new OpenSL player with another format ignored");
            return res;
        }
    } else {
        g_rec.channels = ch;
        g_rec.sampleRate = rate;
        g_rec.bytesPerSample = bytes;
        g_rec.frameBytes = ch * bytes;
        g_rec.isFloat = isFloat;
        g_rec.formatSet.store(true, std::memory_order_release);
    }
    g_ue4SlPlayerObj.store(*pPlayer, std::memory_order_release);
    LOGI("Game audio recorder: UE4 OpenSL player %p (%u Hz, %u ch, %u bytes%s)",
         reinterpret_cast<const void*>(*pPlayer), rate, ch, bytes, isFloat ? ", float" : "");
    return res;
}

SLresult hook_slObjGetInterface(SLObjectItf self, const SLInterfaceID iid, void* pInterface) {
    SLresult res = g_origSlObjGetInterface(self, iid, pInterface);
    if (res != SL_RESULT_SUCCESS || pInterface == nullptr) return res;
    if (self == g_ue4SlEngineObj.load(std::memory_order_acquire) && sl_iid_equals(iid, SL_IID_ENGINE)) {
        SLEngineItf eng = *static_cast<SLEngineItf*>(pInterface);
        g_ue4SlEngineItf.store(eng, std::memory_order_release);
        patch_sl_slot(&(*eng)->CreateAudioPlayer, hook_slCreateAudioPlayer, &g_origSlCreateAudioPlayer);
    } else if (self == g_ue4SlPlayerObj.load(std::memory_order_acquire) &&
               (sl_iid_equals(iid, SL_IID_BUFFERQUEUE) || sl_iid_equals(iid, SL_IID_ANDROIDSIMPLEBUFFERQUEUE))) {
        // SLAndroidSimpleBufferQueueItf_ starts with the same Enqueue(self, buffer, size) slot.
        SLBufferQueueItf bq = *static_cast<SLBufferQueueItf*>(pInterface);
        if (patch_sl_slot(&(*bq)->Enqueue, hook_slBqEnqueue, &g_origSlBqEnqueue)) {
            g_ue4SlPlayerBq.store(bq, std::memory_order_release);
            rec_start();
        }
    }
    return res;
}

SLresult hook_slCreateEngine(SLObjectItf* pEngine, SLuint32 numOptions, const SLEngineOption* options,
                             SLuint32 numItf, const SLInterfaceID* ids, const SLboolean* req) {
    SLresult res = g_origSlCreateEngine(pEngine, numOptions, options, numItf, ids, req);
    if (res == SL_RESULT_SUCCESS && pEngine != nullptr && *pEngine != nullptr) {
        g_ue4SlEngineObj.store(*pEngine, std::memory_order_release);
        patch_sl_slot(&(**pEngine)->GetInterface, hook_slObjGetInterface, &g_origSlObjGetInterface);
        LOGI("Game audio recorder: hooked UE4 OpenSL engine %p", reinterpret_cast<const void*>(*pEngine));
    }
    return res;
}

void install_hooks() {
    if (g_hooksInstalled) return;
    g_ue4Base = find_ue4_base();
    if (!g_ue4Base) {
        LOGE("libUE4.so not found via dl_iterate_phdr!");
        return;
    }
    LOGI("Found libUE4.so base=0x%lx; installing GOT hooks...", static_cast<unsigned long>(g_ue4Base));
    bool ok = true;
    ok &= patch_got(kGotANativeWindowGetWidth,  hook_ANativeWindow_getWidth,  &g_origGetWidth);
    ok &= patch_got(kGotANativeWindowGetHeight, hook_ANativeWindow_getHeight, &g_origGetHeight);
    ok &= patch_got(kGotEglCreateWindowSurface, hook_eglCreateWindowSurface,  &g_origEglCreateWindowSurf);
    ok &= patch_got(kGotEglQuerySurface,        hook_eglQuerySurface,         &g_origEglQuerySurface);
    ok &= patch_got(kGotEglMakeCurrent,         hook_eglMakeCurrent,          &g_origEglMakeCurrent);
    ok &= patch_got(kGotEglDestroyContext,      hook_eglDestroyContext,       &g_origEglDestroyContext);
    ok &= patch_got(kGotEglGetProcAddress,      hook_eglGetProcAddress,       &g_origEglGetProcAddress);
    ok &= patch_got(kGotEglSwapBuffers,         hook_eglSwapBuffers,          &g_origEglSwapBuffers);
    ok &= patch_got(kGotGlBindFramebuffer,      hook_glBindFramebuffer,       &g_origGlBindFramebuffer);
    ok &= patch_got(kGotGlColorMask,            hook_glColorMask,             &g_origGlColorMask);
    ok &= patch_got(kGotGlBlendFuncSeparate,    hook_glBlendFuncSeparate,     &g_origGlBlendFuncSeparate);
    ok &= patch_got(kGotGlBlendFunc,            hook_glBlendFunc,             &g_origGlBlendFunc);
    if (patch_got(kVtblAnalogCursorHandleAnalog, hook_AnalogCursor_HandleAnalogInputEvent, &g_origAnalogCursorHandleAnalog)) {
        LOGI("Hooked FStAnalogCursor::HandleAnalogInputEvent (0x79b2ac8) -> free sticks in VR Battle HUD!");
    }
    if (patch_got(kVtblAnalogCursorHandleKeyDown, hook_AnalogCursor_HandleKeyDownEvent, &g_origAnalogCursorHandleKeyDown) &&
        patch_got(kVtblAnalogCursorHandleKeyUp, hook_AnalogCursor_HandleKeyUpEvent, &g_origAnalogCursorHandleKeyUp)) {
        LOGI("Hooked FStAnalogCursor::HandleKeyDown/UpEvent -> A jumps in the VR Battle HUD off HUD elements");
    }

    // [FF7FS local preservation] Game audio recorder (off unless settings.ini [VR] record_game_audio = true)
    if (read_vr_bool_setting("record_game_audio", false)) {
        g_recMaxBytes = static_cast<uint64_t>(read_vr_int_setting("game_audio_max_mb", 4096, 200, 65536)) << 20;
        if (patch_got(kGotSlCreateEngine, hook_slCreateEngine, &g_origSlCreateEngine)) {
            LOGI("Game audio recorder armed (settings.ini [VR] record_game_audio = true, max %llu MB)",
                 static_cast<unsigned long long>(g_recMaxBytes >> 20));
        }
    }

    g_hooksInstalled = ok;
    LOGI("GOT hooks installed: %s", ok ? "ALL OK" : "PARTIAL");
    // Ensure r.MobileContentScaleFactor=0 and Slate.DrawToVRRenderTarget=0 are active early
    force_native_mobile_scale();
    pthread_t th{};
    if (pthread_create(&th, nullptr, early_engine_watcher, nullptr) == 0) {
        pthread_detach(th);
    }
}

} // namespace

extern "C" JNIEXPORT jint JNICALL JNI_OnLoad(JavaVM* vm, void*) {
    g_vm = vm;
    LOGI("libff7fs_openxr Phase 3 JNI_OnLoad vm=%p", vm);
    install_hooks();
    return JNI_VERSION_1_6;
}

extern "C" JNIEXPORT void JNICALL
Java_com_epicgames_ue4_GameActivity_ff7fsVrOnCreate(JNIEnv* env, jclass, jobject activity) {
    if (g_activity) {
        env->DeleteGlobalRef(g_activity);
    }
    g_activity = env->NewGlobalRef(activity);
    LOGI("ff7fsVrOnCreate activity=%p", g_activity);
    if (!g_hooksInstalled) {
        install_hooks();
    }
}
