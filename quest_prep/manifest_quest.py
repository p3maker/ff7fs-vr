"""The FF7FS manifest edits applied to the compiled (binary) AndroidManifest.xml, without apktool.

The same edits as patches/apk/patch_base.py (AppGuard removal, shared with emulador-pc-git) and
patches/apk/patch_quest.py (Meta Quest / OpenXR) make on the apktool-decoded text manifest; a
build with each path must give the same `aapt2 dump xmltree` apart from line numbers.

    python quest_prep/manifest_quest.py <in AndroidManifest.xml (binary)> <out>
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quest_prep.axml import ANDROID_NS, Element, decode, encode, new_element  # noqa: E402

APPGUARD_APPLICATION = "android.support.v4.soft.ApplicationMain"
ORIGINAL_APPLICATION = "androidx.multidex.MultiDexApplication"


def _only(items: list[Element], what: str) -> Element:
    if len(items) != 1:
        raise AssertionError(f"Expected one {what}, found {len(items)}")
    return items[0]


def _activity(app: Element, name: str) -> Element:
    return _only([a for a in app.find_all("activity") if a.get("name") == name], f"activity {name}")


def _is_launcher_filter(f: Element) -> bool:
    actions = [a.get("name") for a in f.find_all("action")]
    cats = [c.get("name") for c in f.find_all("category")]
    return actions == ["android.intent.action.MAIN"] and cats == ["android.intent.category.LAUNCHER"]


def patch_manifest_tree(root: Element, debuggable: bool = True) -> None:
    """debuggable=True matches the PC build (patch_quest.py: adb run-as for development);
    the prep app builds the game for players with debuggable=False."""
    assert root.name == "manifest", root.name
    app = _only(root.find_all("application"), "<application>")

    # patch_base.py: original Application class; drop the protection's unknown attribute.
    assert app.get("name") in (APPGUARD_APPLICATION, ORIGINAL_APPLICATION), app.get("name")
    app.set("name", ORIGINAL_APPLICATION)
    app.remove_attr("manageSpace")

    # patch_quest.py: debuggable (run-as), cleartext to the local server, game category.
    for el in root.iter():
        a = el.attr("debuggable")
        if a is not None:
            el.set("debuggable", debuggable)
    added = (("debuggable", True),) if debuggable else ()
    for name, value in (*added, ("usesCleartextTraffic", True), ("isGame", True), ("appCategory", 0)):
        if app.attr(name) is None:
            app.set(name, value)

    # Microphone optional, gamepad optional (right after the microphone feature).
    top = root.children
    mic = _only([e for e in top if e.name == "uses-feature" and e.get("name") == "android.hardware.microphone"
                 and e.get("required") is not None and e.attr("required").data == 0xFFFFFFFF],
                "required microphone uses-feature")
    mic.set("required", False)
    line = mic.line
    top.insert(top.index(mic) + 1, new_element("uses-feature", line, name="android.hardware.gamepad", required=False))

    # OpenXR permissions, head tracking, Quest overlay keyboard: right before <application>.
    at = top.index(app)
    line = app.line
    headtracking = new_element("uses-feature", line, name="android.hardware.vr.headtracking", required=True)
    headtracking.set("version", 1)
    top[at:at] = [
        new_element("uses-permission", line, name="org.khronos.openxr.permission.OPENXR"),
        new_element("uses-permission", line, name="org.khronos.openxr.permission.OPENXR_SYSTEM"),
        headtracking,
        new_element("uses-feature", line, name="oculus.software.overlay_keyboard", required=False),
    ]

    # OpenXR runtime broker and services: first in the first <queries> (the manifest has two).
    queries = root.find_all("queries")[0]
    line = queries.line
    intents = []
    for action in ("org.khronos.openxr.OpenXRRuntimeService", "org.khronos.openxr.OpenXRApiLayerService"):
        intent = new_element("intent", line)
        intent.children.append(new_element("action", line, name=action))
        intents.append(intent)
    queries.children[0:0] = [
        new_element("provider", line,
                    authorities="org.khronos.openxr.runtime_broker;org.khronos.openxr.system_runtime_broker"),
        *intents,
    ]

    # Quest metadata: last in <application>.
    line = app.end_line
    app.children += [
        new_element("meta-data", line, name="com.oculus.supportedDevices", value="quest2|questpro|quest3|quest3s"),
        new_element("meta-data", line, name="com.oculus.vr.focusaware", value=True),
    ]

    # Launcher: from SplashActivity to GameActivity, with the VR categories.
    splash = _activity(app, "com.epicgames.ue4.SplashActivity")
    launcher = _only([f for f in splash.find_all("intent-filter") if _is_launcher_filter(f)],
                     "SplashActivity MAIN/LAUNCHER intent-filter")
    splash.children.remove(launcher)
    game = _activity(app, "com.epicgames.ue4.GameActivity")
    lib_name = _only([m for m in game.find_all("meta-data") if m.get("name") == "android.app.lib_name"],
                     "GameActivity lib_name meta-data")
    line = lib_name.line
    flt = new_element("intent-filter", line)
    flt.children.append(new_element("action", line, name="android.intent.action.MAIN"))
    for cat in ("android.intent.category.LAUNCHER", "org.khronos.openxr.intent.category.IMMERSIVE_HMD",
                "com.oculus.intent.category.VR"):
        flt.children.append(new_element("category", line, name=cat))
    game.children.insert(game.children.index(lib_name) + 1, flt)


def patch_manifest_bytes(data: bytes, debuggable: bool = True) -> bytes:
    doc = decode(data)
    patch_manifest_tree(doc.root, debuggable)
    return encode(doc)


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    Path(sys.argv[2]).write_bytes(patch_manifest_bytes(Path(sys.argv[1]).read_bytes()))
    print("[manifest_quest] AndroidManifest.xml: AppGuard Application, debuggable, cleartext, OpenXR, Quest launcher")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
