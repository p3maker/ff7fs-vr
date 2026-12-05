#!/usr/bin/env python3
"""Meta Quest 3 edits on an apktool-decoded FF7FS 1.0.28 base APK, applied after patch_base.py.

    python patches/apk/patch_quest.py <decoded_base_dir>

AndroidManifest.xml:
  - android:debuggable="true" (adb run-as without root: the DLC paks are still copied into the
    app's private files/ by tools/quest_session.py deploy --dlc, and logs are read the same way)
  - android:usesCleartextTraffic="true" (local HTTP/WS server without a system CA)
  - android:isGame / appCategory=game; microphone optional; gamepad optional
  - OpenXR permissions, head tracking, Quest overlay keyboard, OpenXR broker <queries>
  - com.oculus.supportedDevices + focusaware; MAIN/LAUNCHER moved to GameActivity with the
    IMMERSIVE_HMD and com.oculus.intent.category.VR categories
smali_classes2/com/epicgames/ue4/GameActivity.smali:
  - loads libopenxr_loader.so, libff7fs_openxr.so and libff7fs_host.so after libc++_shared.so
  - calls the native ff7fsHostOnCreate(Activity) (quest_host/: installs the mod paks, starts the
    in-game server) and ff7fsVrOnCreate(Activity) from onCreate, before UE4 starts
  - Quest overlay keyboard: moves the hidden EditText to Y=1.0f after showSoftInput()

Every edit asserts its anchor, so an unexpected base APK fails instead of producing a broken build.
"""
from __future__ import annotations

import sys
from pathlib import Path


def patch_manifest(manifest_path: Path) -> None:
    text = manifest_path.read_text(encoding="utf-8")
    assert "<application " in text
    app_tag = text.split("<application ", 1)[1].split(">", 1)[0]
    extra = []
    if "android:debuggable=" not in app_tag:
        extra.append('android:debuggable="true"')
    if "android:usesCleartextTraffic=" not in app_tag:
        extra.append('android:usesCleartextTraffic="true"')
    if "android:isGame=" not in app_tag:
        extra.append('android:isGame="true"')
    if "android:appCategory=" not in app_tag:
        extra.append('android:appCategory="game"')
    if extra:
        text = text.replace("<application ", "<application " + " ".join(extra) + " ", 1)
    text = text.replace('android:debuggable="false"', 'android:debuggable="true"')

    mic = '<uses-feature android:name="android.hardware.microphone" android:required="true"/>'
    assert mic in text, "Expected microphone uses-feature not found"
    text = text.replace(
        mic,
        '<uses-feature android:name="android.hardware.microphone" android:required="false"/>\n'
        '    <uses-feature android:name="android.hardware.gamepad" android:required="false"/>',
    )

    vr_perms = (
        '    <uses-permission android:name="org.khronos.openxr.permission.OPENXR"/>\n'
        '    <uses-permission android:name="org.khronos.openxr.permission.OPENXR_SYSTEM"/>\n'
        '    <uses-feature android:name="android.hardware.vr.headtracking" android:required="true" android:version="1"/>\n'
        '    <uses-feature android:name="oculus.software.overlay_keyboard" android:required="false"/>\n'
    )
    text = text.replace("<application ", vr_perms + "    <application ", 1)

    oxr_queries = (
        '        <provider android:authorities="org.khronos.openxr.runtime_broker;org.khronos.openxr.system_runtime_broker"/>\n'
        '        <intent>\n'
        '            <action android:name="org.khronos.openxr.OpenXRRuntimeService"/>\n'
        '        </intent>\n'
        '        <intent>\n'
        '            <action android:name="org.khronos.openxr.OpenXRApiLayerService"/>\n'
        '        </intent>\n'
    )
    assert "<queries>\n" in text, "Expected <queries> block not found"
    text = text.replace("<queries>\n", "<queries>\n" + oxr_queries, 1)

    vr_meta = (
        '        <meta-data android:name="com.oculus.supportedDevices" android:value="quest2|questpro|quest3|quest3s"/>\n'
        '        <meta-data android:name="com.oculus.vr.focusaware" android:value="true"/>\n'
    )
    text = text.replace("</application>", vr_meta + "    </application>", 1)

    splash_filter = (
        '            <intent-filter>\n'
        '                <action android:name="android.intent.action.MAIN"/>\n'
        '                <category android:name="android.intent.category.LAUNCHER"/>\n'
        '            </intent-filter>\n'
    )
    assert splash_filter in text, "Expected SplashActivity MAIN/LAUNCHER intent-filter not found"
    text = text.replace(splash_filter, "", 1)
    anchor = '            <meta-data android:name="android.app.lib_name" android:value="UE4"/>\n'
    assert anchor in text, "Expected GameActivity lib_name meta-data not found"
    text = text.replace(
        anchor,
        anchor
        + '            <intent-filter>\n'
        '                <action android:name="android.intent.action.MAIN"/>\n'
        '                <category android:name="android.intent.category.LAUNCHER"/>\n'
        '                <category android:name="org.khronos.openxr.intent.category.IMMERSIVE_HMD"/>\n'
        '                <category android:name="com.oculus.intent.category.VR"/>\n'
        '            </intent-filter>\n',
        1,
    )
    manifest_path.write_text(text, encoding="utf-8")
    print("[patch_quest] AndroidManifest.xml: debuggable, cleartext, OpenXR, Quest launcher", flush=True)


def patch_gameactivity(base_dir: Path) -> None:
    ga = base_dir / "smali_classes2" / "com" / "epicgames" / "ue4" / "GameActivity.smali"
    assert ga.is_file(), f"Missing {ga}"
    text = ga.read_text(encoding="utf-8")

    load_anchor = (
        '    const-string v0, "c++_shared"\n\n'
        '    invoke-static {v0}, Ljava/lang/System;->loadLibrary(Ljava/lang/String;)V\n'
    )
    assert load_anchor in text, "Expected loadLibrary c++_shared anchor not found in GameActivity.smali"
    text = text.replace(
        load_anchor,
        load_anchor + '\n'
        '    const-string v0, "openxr_loader"\n\n'
        '    invoke-static {v0}, Ljava/lang/System;->loadLibrary(Ljava/lang/String;)V\n\n'
        '    const-string v0, "ff7fs_openxr"\n\n'
        '    invoke-static {v0}, Ljava/lang/System;->loadLibrary(Ljava/lang/String;)V\n\n'
        '    const-string v0, "ff7fs_host"\n\n'
        '    invoke-static {v0}, Ljava/lang/System;->loadLibrary(Ljava/lang/String;)V\n',
        1,
    )

    # Before invoke-super NativeActivity.onCreate, which starts UE4: the host installs the mod
    # paks and Engine.ini first, then starts the in-game server in its own thread.
    oncreate_anchor = '    sput-object v8, Lcom/epicgames/ue4/GameActivity;->a1:Lcom/epicgames/ue4/GameActivity;\n'
    assert oncreate_anchor in text, "Expected onCreate a1 anchor not found in GameActivity.smali"
    text = text.replace(
        oncreate_anchor,
        oncreate_anchor + '\n'
        '    invoke-static {v8}, Lcom/epicgames/ue4/GameActivity;->ff7fsHostOnCreate(Landroid/app/Activity;)V\n\n'
        '    invoke-static {v8}, Lcom/epicgames/ue4/GameActivity;->ff7fsVrOnCreate(Landroid/app/Activity;)V\n',
        1,
    )

    text += '\n.method public static native ff7fsVrOnCreate(Landroid/app/Activity;)V\n.end method\n'
    text += '\n.method public static native ff7fsHostOnCreate(Landroid/app/Activity;)V\n.end method\n'

    # UE4 keeps EditText E at Y=-1000.0f until onGlobalLayout() sees a 2D keyboard resize, and
    # GameActivity$j0.onTextChanged() ignores input while E.getY() <= 0. The Quest overlay keyboard
    # floats in VR without resizing the window, so move E to Y=1.0f right after showSoftInput().
    vk_anchor = (
        '    invoke-virtual {v0, v1, v3}, Landroid/view/inputmethod/InputMethodManager;->showSoftInput(Landroid/view/View;I)Z\n\n'
        '    invoke-virtual {p0, v2}, Lcom/epicgames/ue4/GameActivity;->nativeVirtualKeyboardVisible(Z)V\n'
    )
    assert vk_anchor in text, "Expected showSoftInput anchor not found in GameActivity.smali"
    text = text.replace(
        vk_anchor,
        '    invoke-virtual {v0, v1, v3}, Landroid/view/inputmethod/InputMethodManager;->showSoftInput(Landroid/view/View;I)Z\n\n'
        '    move-result v4\n\n'
        '    const/high16 v0, 0x3f800000    # 1.0f\n\n'
        '    invoke-virtual {v1, v0}, Landroid/widget/EditText;->setY(F)V\n\n'
        '    const-string v0, "FF7FS_VK"\n\n'
        '    if-eqz v4, :cond_vk_fail\n\n'
        '    const-string v1, "showSoftInput(E, 0) -> true (Quest overlay keyboard)"\n\n'
        '    goto :goto_vk_log\n\n'
        '    :cond_vk_fail\n'
        '    const-string v1, "showSoftInput(E, 0) -> false"\n\n'
        '    :goto_vk_log\n'
        '    invoke-static {v0, v1}, Landroid/util/Log;->i(Ljava/lang/String;Ljava/lang/String;)I\n\n'
        '    invoke-virtual {p0, v2}, Lcom/epicgames/ue4/GameActivity;->nativeVirtualKeyboardVisible(Z)V\n',
        1,
    )
    ga.write_text(text, encoding="utf-8")
    print("[patch_quest] GameActivity.smali: OpenXR + host libraries, ff7fsHostOnCreate, ff7fsVrOnCreate, "
          "Quest keyboard", flush=True)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    base = Path(sys.argv[1])
    patch_manifest(base / "AndroidManifest.xml")
    patch_gameactivity(base)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
