#!/usr/bin/env python3
"""Build the Quest prep app (io.github.p3maker.ff7fsvr) on the PC, without Gradle.

  1. aapt2 link: quest_prep/app/AndroidManifest.xml against android.jar (platform 34)
  2. javac + d8: quest_prep/java/ (DexTool) and quest_prep/app/java/ with apksig and smali
  3. native libraries: libooz.so (quest_prep/build_ooz.py)
  4. aligned (apk_zip.py) and signed with the app's own key, build/keystore/ff7fsvr-app.p12

The app key is the app's identity on SideQuest: SideQuest and Android only accept updates signed
with it. It is generated once, never committed; back it up (keys.txt records where it is).

    python quest_prep/build_prep_app.py     ->  build/prep/ff7fsvr.apk
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402
from quest_prep.apk_zip import check_alignment, rewrite_apk  # noqa: E402
from quest_prep.prep_tools import fetch, manifest, smali_jars  # noqa: E402

APP_DIR = ROOT / "quest_prep" / "app"
JAVA_DIRS = (ROOT / "quest_prep" / "java", APP_DIR / "java")
OUT = ROOT / "build" / "prep" / "ff7fsvr.apk"
APP_KEYSTORE = ROOT / "build" / "keystore" / "ff7fsvr-app.p12"
APP_KEY_ALIAS = "ff7fsvr"
MIN_SDK, TARGET_SDK = 29, 32


def android_jar() -> Path:
    cfg = manifest("android_platform")
    dest = toolchain.RUNTIME / cfg["dest"] / "android.jar"
    if not dest.is_file():
        archive = fetch(cfg["url"], cfg["sha256"], toolchain.RUNTIME / "downloads" / cfg["url"].rsplit("/", 1)[1])
        import io
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(cfg["member"]))
    return dest


def apksig_jar() -> Path:
    cfg = manifest("apksig")
    dest = toolchain.RUNTIME / cfg["dest"] / cfg["url"].rsplit("/", 1)[1]
    fetch(cfg["url"], cfg["sha256"], dest)
    return dest


def app_keystore(jdk: Path) -> tuple[Path, str]:
    if not APP_KEYSTORE.is_file():
        APP_KEYSTORE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ff7fs_ks_") as tmp:  # keytool dislikes non-ASCII paths
            ks = Path(tmp) / APP_KEYSTORE.name
            subprocess.run([str(jdk / "keytool.exe"), "-genkeypair", "-keystore", str(ks), "-storetype", "PKCS12",
                            "-alias", APP_KEY_ALIAS, "-keyalg", "RSA", "-keysize", "4096", "-validity", "15000",
                            "-storepass", "android", "-keypass", "android",
                            "-dname", "CN=p3maker FF7FS VR Setup, O=p3maker, C=US"],
                           check=True, stdout=subprocess.DEVNULL)
            shutil.copy2(ks, APP_KEYSTORE)
        print(f"[build_prep_app] Generated the app signing key {APP_KEYSTORE.relative_to(ROOT)}: BACK IT UP", flush=True)
    return APP_KEYSTORE, "android"


def build_prep_app() -> Path:
    jdk = toolchain.jdk_bin()
    bt = toolchain.build_tools()
    platform = android_jar()
    libs = smali_jars() + [apksig_jar()]
    from quest_prep.build_ooz import build_ooz
    ooz = build_ooz()
    keystore, password = app_keystore(jdk)
    sources = [s for d in JAVA_DIRS for s in sorted(d.rglob("*.java"))]
    # aapt2 and d8 dislike non-ASCII paths ("Área de Trabalho"): work in %TEMP%.
    with tempfile.TemporaryDirectory(prefix="ff7fs_prep_app_") as tmp_str:
        tmp = Path(tmp_str)
        jar = tmp / "android.jar"
        shutil.copy2(platform, jar)
        local_libs = []
        for lib in libs:
            shutil.copy2(lib, tmp / lib.name)
            local_libs.append(tmp / lib.name)
        shutil.copy2(APP_DIR / "AndroidManifest.xml", tmp / "AndroidManifest.xml")
        linked = tmp / "linked.apk"
        subprocess.run([str(bt / "aapt2.exe"), "link", "-o", str(linked), "-I", str(jar),
                        "--manifest", str(tmp / "AndroidManifest.xml"),
                        "--min-sdk-version", str(MIN_SDK), "--target-sdk-version", str(TARGET_SDK)], check=True)
        classes = tmp / "classes"
        classes.mkdir()
        cp = ";".join(str(p) for p in [jar, *local_libs])
        subprocess.run([str(jdk / "javac.exe"), "--release", "11", "-Xlint:all,-options,-deprecation", "-Werror",
                        "-cp", cp, "-d", str(classes), *map(str, sources)], check=True)
        dex_dir = tmp / "dex"
        dex_dir.mkdir()
        class_files = [str(p) for p in classes.rglob("*.class")]
        subprocess.run([str(jdk / "java.exe"), "-Xmx2g", "-cp", str(bt / "lib" / "d8.jar"), "com.android.tools.r8.D8",
                        "--release", "--min-api", str(MIN_SDK), "--lib", str(jar), "--output", str(dex_dir),
                        *class_files, *map(str, local_libs)], check=True)
        dexes = {p.name: p.read_bytes() for p in sorted(dex_dir.glob("classes*.dex"))}
        unsigned = tmp / "unsigned.apk"
        rewrite_apk(linked, unsigned, added_stored={"lib/arm64-v8a/libooz.so": ooz.read_bytes()}, added_deflated=dexes)
        bad = check_alignment(unsigned)
        if bad:
            raise RuntimeError(f"unaligned: {bad}")
        ks_tmp = tmp / "app.p12"
        shutil.copy2(keystore, ks_tmp)
        signed = tmp / "signed.apk"
        apksigner = bt / "lib" / "apksigner.jar"
        subprocess.run([str(jdk / "java.exe"), "-jar", str(apksigner), "sign", "--ks", str(ks_tmp),
                        "--ks-key-alias", APP_KEY_ALIAS, "--ks-pass", f"pass:{password}", "--key-pass", f"pass:{password}",
                        "--min-sdk-version", str(MIN_SDK), "--out", str(signed), str(unsigned)], check=True)
        subprocess.run([str(jdk / "java.exe"), "-jar", str(apksigner), "verify", str(signed)], check=True)
        OUT.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(signed, OUT)
    print(f"[build_prep_app] {OUT.relative_to(ROOT)} ({OUT.stat().st_size:,} B, {len(dexes)} dex)", flush=True)
    return OUT


if __name__ == "__main__":
    build_prep_app()
