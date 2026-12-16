# Controls — Meta Quest 3

The OpenXR module (`native_vr/ff7fs_openxr.cpp`) turns the Touch Plus controllers into the game's own
gamepad, so every action keeps the official gamepad behaviour. The view switches by itself: a **2D cinema
screen** in the title, lobby and menus, and **stereo 6DoF VR** in matches and training.

## Anywhere

| Input | Action |
|---|---|
| **L3 + R3** (click both thumbsticks) | Recenter the view and the cinema screen |
| Right controller pointer | Laser pointer on menus (cinema screen and in-match menus); head gaze is used if the controller is not tracked |

## Menus (2D cinema screen)

The controllers behave like a standard gamepad (A, B, X, Y, sticks, grips as LB/RB, triggers as LT/RT,
Menu as Start). The **right trigger** also clicks (A) where the laser pointer is aiming.

## Matches (stereo VR)

| Input | Game action |
|---|---|
| Left stick | Move |
| Right stick | Turn the camera |
| **Right trigger** | Shoot (gamepad RT) |
| **Right grip** | Aim / scope zoom (gamepad LT); in first person the scope follows the right hand in 6DoF |
| Left trigger | Gamepad RB |
| Left grip | Gamepad LB |
| A / X | Gamepad A / X |
| **B** | Melee attack (gamepad Y) |
| Y | Gamepad B |
| **R3** (right stick click) | Switch first person ↔ third person |
| **R3 double-click** | Comfort spectator camera (pulled back, world-locked); click again to leave |
| **L3** (left stick click) | The game's R3 actions (signal, item ping, special Materia) |
| **Left Menu** | Show/hide the fixed HUD; the right-controller laser (or head gaze, if the controller is not tracked) points on it, and movement stays free |
| A with the HUD open | Clicks the HUD element under the laser; with the laser off the HUD elements, jumps as usual |
| Right stick up/down | Scroll lists while the HUD is open or a pickup / Death Box list is open |
| Right stick up/down + left trigger or left grip held | Camera pitch, which sets the materia target distance, also with the HUD open and in first person |

A comfort vignette narrows the view during fast movement, falls and smooth turning (matches only). It is
left out of Quest video recordings, screenshots and casting (`settings.ini` `[VR]`
`hide_vignette_in_recordings`, default `true`); you still see it in the headset.

### Recording videos

While the vignette is hidden from a recording, Horizon OS also mutes the game in that recording. To get
the full sound back:

1. Set `settings.ini` `[VR]` `record_game_audio = true` (default `false`) and deploy. The game then saves
   its own audio on the headset while you play, about 11 MB per minute, in
   `Android/data/com.square_enix.android_googleplay.ff7fsww/files/ff7fs_recordings/`. When they pass
   `game_audio_max_mb` (default 4096, about 6 hours), the oldest files are deleted as a new one starts.
2. Record with the Quest as usual (for example SideQuest, both eyes).
3. Copy the video to the PC, connect the headset over USB and drag the video onto
   `Quest Video Audio.bat` (needs FFmpeg on `PATH`). Next to the video it writes:
   - `<video>-game-audio.mkv`: the same side-by-side video, untouched, with the full game audio synced to
     it and each eye shown square, as recorded (for local players such as Skybox, and as an archive);
   - `<video>-game-audio-vr180.mp4`: the copy for YouTube. The YouTube app on Quest does not play plain
     side-by-side 3D, so each eye is placed in a 180-degree view (5760x2880, 60 fps) with VR180 metadata;
     it plays in 3D in the YouTube app and as a VR video elsewhere. This takes about 2.3 times the video
     length on a PC with a recent AMD GPU.

   At the end it asks before deleting the used audio files from the headset.
4. For a video that already has its sound, drag it onto `Quest Video VR180.bat` to make only the VR180
   copy (no headset needed). Add `--vr180-test` on the command line to convert 15 s first and check it
   on YouTube.

Keep the Quest's file name: the start time in it is used to find the matching audio. The sync compares
the saved audio with the parts of the video that kept their sound and corrects clock drift in long
videos; a few seconds standing still or in the lobby are enough. A video that is muted from start to
end is synced by the recording times only, which may be off by a fraction of a second (the tool warns).
Only the game's sound is saved, not the Quest's system sounds.

## Bluetooth gamepads

Gamepads such as the SteelSeries Nimbus use the game's factory layout. The inverted left Y axis is fixed
natively (`patches/binary/patch_libue4_quest.py`, `0x3e06108`).
