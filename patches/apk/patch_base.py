"""Apply offline preservation edits to an apktool-decoded FF7FS base APK (1.0.25 and 1.0.28).

    python patch_base.py [decoded_base_dir]   # default: ./base (1.0.25)

The manifest and smali edits are also importable (patch_manifest_text, patch_smali), so a build
without apktool can apply the same smali edits to classes it disassembled itself.
"""
from pathlib import Path
import sys
import re

ROOT = Path(__file__).resolve().parent


def patch_manifest_text(text: str) -> str:
    old = 'android:name="android.support.v4.soft.ApplicationMain"'
    new = 'android:name="androidx.multidex.MultiDexApplication"'
    assert old in text or new in text
    text = text.replace(old, new)
    # Protection added an unrecognized framework attribute; AAPT rejects it.
    return text.replace(' android:manageSpace="true"', '')


def patch_smali(base: Path) -> None:
    """Edits under <base>/smali_classes2/: Diresu stubs, AppguardCallback, hidden EditText bar."""
    # The native UE4 plugin resolves the public Diresu Java entry points through JNI.
    # Preserve names/signatures; avoid loading libdiresu or calling native monitors.
    p = base / 'smali_classes2/com/nhnent/appguard/Diresu.smali'
    text = '''.class public Lcom/nhnent/appguard/Diresu;
.super Ljava/lang/Object;

.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
'''
    for signature in ['b(I)V', 'c()V', 'e([B)V', 'o(Ljava/lang/String;Ljava/lang/String;ZZ)V', 's(Ljava/lang/String;)V']:
        text += f'\n.method public static {signature}\n    .locals 0\n    return-void\n.end method\n'
    for signature in ['bp(I)I', 'cd()I', 'ed([B)I', 'cb(Ljava/lang/String;Ljava/lang/String;ZZ)I', 'su(Ljava/lang/String;)I']:
        text += f'\n.method public static {signature}\n    .locals 1\n    const/4 v0, 0x0\n    return v0\n.end method\n'
    p.write_text(text, encoding='utf-8')

    # Ignore unsolicited security callback delivery in this offline build.
    p = base / 'smali_classes2/com/epicgames/ue4/GameActivity.smali'
    text = p.read_text(encoding='utf-8')
    pattern = r'(?ms)^\.method public static AppguardCallback\(Ljava/lang/String;\)V\r?\n.*?^\.end method'
    text, count = re.subn(pattern, '.method public static AppguardCallback(Ljava/lang/String;)V\n    .locals 0\n    return-void\n.end method', text)
    assert count == 1

    # Hide UE4's redundant white Android.NewKeyboard EditText bar at the bottom of the screen
    # while keeping focus & physical PC keyboard input fully functional.
    kb_pattern = (
        r'iget-object v0, p0, Lcom/epicgames/ue4/GameActivity;->E:Lcom/epicgames/ue4/GameActivity\$v0;\s+'
        r'const/4 v1, -0x1\s+'
        r'invoke-virtual \{v0, v1\}, Landroid/widget/EditText;->setBackgroundColor\(I\)V\s+'
        r'iget-object v0, p0, Lcom/epicgames/ue4/GameActivity;->E:Lcom/epicgames/ue4/GameActivity\$v0;\s+'
        r'new-instance v2, Landroid/widget/RelativeLayout\$LayoutParams;\s+'
        r'const/4 v3, -0x2\s+'
        r'invoke-direct \{v2, v1, v3\}, Landroid/widget/RelativeLayout\$LayoutParams;-><init>\(II\)V\s+'
        r'invoke-virtual \{v0, v2\}, Landroid/widget/EditText;->setLayoutParams\(Landroid/view/ViewGroup\$LayoutParams;\)V'
    )
    kb_replacement = (
        'iget-object v0, p0, Lcom/epicgames/ue4/GameActivity;->E:Lcom/epicgames/ue4/GameActivity$v0;\n\n'
        '    const/4 v1, 0x0\n\n'
        '    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setBackgroundColor(I)V\n\n'
        '    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setTextColor(I)V\n\n'
        '    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setCursorVisible(Z)V\n\n'
        '    const/4 v2, 0x0\n\n'
        '    invoke-virtual {v0, v2}, Landroid/widget/EditText;->setAlpha(F)V\n\n'
        '    new-instance v2, Landroid/widget/RelativeLayout$LayoutParams;\n\n'
        '    const/4 v1, 0x1\n\n'
        '    const/4 v3, 0x1\n\n'
        '    invoke-direct {v2, v1, v3}, Landroid/widget/RelativeLayout$LayoutParams;-><init>(II)V\n\n'
        '    invoke-virtual {v0, v2}, Landroid/widget/EditText;->setLayoutParams(Landroid/view/ViewGroup$LayoutParams;)V'
    )
    text, kb_count = re.subn(kb_pattern, kb_replacement, text, count=1)
    assert kb_count == 1, f'Expected VirtualKeyboard EditText block in GameActivity.smali (matched {kb_count})'
    p.write_text(text, encoding='utf-8')


def main() -> int:
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'base'
    manifest = base / 'AndroidManifest.xml'
    manifest.write_text(patch_manifest_text(manifest.read_text(encoding='utf-8')), encoding='utf-8')
    patch_smali(base)
    print('Restored original Application; replaced Diresu entry points; disabled AppguardCallback; hid white EditText bar.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
