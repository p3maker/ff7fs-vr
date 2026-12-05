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

A comfort vignette narrows the view during fast movement, falls and smooth turning (matches only).

## Bluetooth gamepads

Gamepads such as the SteelSeries Nimbus use the game's factory layout. The inverted left Y axis is fixed
natively (`patches/binary/patch_libue4_quest.py`, `0x3e06108`).
