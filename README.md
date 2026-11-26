# vrestore

Restore and enhance digitized home videos: Super 8 film scans, VHS / S-VHS,
Hi8 / Video8 and MiniDV / Digital8 tape captures.

Examples that I have made with the app but there is much more options than used in these:
<img width="1242" height="460" alt="image" src="https://github.com/user-attachments/assets/30a8a082-b0d5-4151-a590-1bcf36b45c8e" />
<img width="1600" height="1171" alt="image" src="https://github.com/user-attachments/assets/c99ac29f-c181-485a-b3fd-2f11702856b3" />

## Download

[![Download for Windows](https://img.shields.io/badge/Download_for_Windows-vrestore--setup.exe-2563eb?style=for-the-badge)](https://github.com/jaakkotyy/vrestore/releases/latest/download/vrestore-setup.exe)

1. Click the button. `vrestore-setup.exe` (about 145 MB) downloads.
2. Open it. If Windows says **"Windows protected your PC"**, click
   **More info**, then **Run anyway**. (vrestore is safe, but it is not signed
   with a paid certificate, so Windows does not recognise it yet.)
3. Click **Install**. vrestore opens; next time, find it in the Start menu.

Windows 10 or 11, 64-bit. Everything it needs is included. To remove it:
Settings → Apps → Installed apps → vrestore → Uninstall. If you would rather
not install anything, the [release page](https://github.com/jaakkotyy/vrestore/releases/latest)
also has a zip to unzip and run.

If your browser says the file "isn't commonly downloaded", choose **Keep**
(in Edge: the **…** next to the download → **Keep** → **Show more** →
**Keep anyway**).

The rest of this page is for the command line and for developers; the app's
**Help** tab explains everything you need in the window.

---

```powershell
restore tape.avi -o tape.mp4 --preset vhs --upscale 2 --denoise medium
```

vrestore is a command-line tool. It reads a capture, works out what it is
(interlaced or not, field order, black borders, audio), and builds a chain of
FFmpeg filters for that kind of footage:

| Stage | What it does | Tool |
|---|---|---|
| Deinterlace | Turns 50i/60i tape into smooth 50p/60p (or 25p/30p) | FFmpeg `bwdif` |
| Film speed fix | Plays 18 fps film at its real speed, or removes the doubled frames of a projector capture | `setpts`, `mpdecimate` |
| Crop | Removes black capture borders and VHS head-switching noise | `cropdetect`, `crop` |
| Deflicker | Evens out film brightness flicker | `deflicker` |
| Stabilize | Smooths handheld shake and film gate weave (two passes) | `vid.stab` |
| Denoise | Tape noise or film grain | `hqdn3d` (fast) or `nlmeans` (keeps detail; on the GPU via Vulkan) |
| Color | Auto levels, faded-film cast removal, white balance, saturation | `normalize`, `colorbalance`, `eq`, … |
| Frame interpolation | Real in-between frames: 25p → 50p, 18 fps film → 50p | `minterpolate` |
| Upscale | AI upscaling 2×/3×/4× on the GPU, in resumable chunks | Real-ESRGAN (ncnn-vulkan) |
| Clarity | Local contrast for a punchier, more modern look (adds no detail) | `unsharp` (wide) |
| Sharpen | Crisper edges at the final size, brightness only | `cas` (adaptive) or `unsharp` |
| Audio | Keeps tape audio in sync, removes hum and hiss, normalizes loudness | `aresample`, `afftdn`, `loudnorm` |
| Encode | H.264 or H.265 in MP4, MKV or MOV | `libx264`, `libx265` |

It also has a side-by-side **preview** (`--preview 1:30`), a **dry run** that
prints every FFmpeg command without running it, progress bars, and a log file
for each run.

---

## Contents

- [Download](#download)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Presets](#presets)
- [Recommended workflow](#recommended-workflow)
- [A whole folder of videos](#a-whole-folder-of-videos)
- [The stages in detail](#the-stages-in-detail)
- [Speed and disk space](#speed-and-disk-space)
- [Configuration](#configuration)
- [Long runs, interruptions and temporary files](#long-runs-interruptions-and-temporary-files)
- [Command reference](#command-reference)
- [Troubleshooting](#troubleshooting)
- [A downloadable app for others](#a-downloadable-app-for-others)
- [Development](#development)
- [Roadmap](#roadmap)
- [License](#license)

---

## Requirements

- **Python 3.11** or newer.
- **FFmpeg 6.1** or newer, with `ffprobe`. Stabilization needs a build with
  vid.stab (the Windows "full" build has it).
- **Optional, for `--upscale`: Real-ESRGAN ncnn-vulkan.** It runs on any GPU
  with Vulkan drivers: AMD, NVIDIA or Intel. It does **not** need CUDA or
  PyTorch, so AMD Radeon cards work.
- **A GPU is optional.** Besides upscaling, the GPU also runs `nlmeans`
  denoising (FFmpeg's `nlmeans_vulkan`), about 12× faster. Without a GPU,
  everything except upscaling still works; `nlmeans` then runs on the CPU.

vrestore is developed and tested on Windows 11 with FFmpeg 9.1 and an AMD
Radeon RX 7800 XT. The code avoids Windows-only features and should run on
Linux and macOS, but it has not been tested there.

## Installation

### 1. vrestore

In the vrestore folder (the one with `pyproject.toml`):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

This installs the `restore` command into the virtual environment, as
`.\.venv\Scripts\restore.exe`. Either run it with that path, or activate the
environment first (`.\.venv\Scripts\Activate.ps1`) and type `restore`.

On Linux and macOS: `python3 -m venv .venv`, `.venv/bin/pip install -e .`,
then `.venv/bin/restore`.

### 2. FFmpeg

**Windows:**

```powershell
winget install Gyan.FFmpeg
```

This is the "full" build, which includes vid.stab. Open a **new** terminal
afterwards, so that `ffmpeg` is on the PATH.

**Linux:** `sudo apt install ffmpeg` (or your distribution's package).
**macOS:** `brew install ffmpeg`.

Check that the build has everything vrestore uses:

```powershell
ffmpeg -hide_banner -filters | Select-String "bwdif|vidstab|nlmeans|minterpolate|loudnorm|afftdn|drawtext"
```

On Linux or macOS, use `grep -E` instead of `Select-String`. vrestore also
checks this itself before a run, and names any filter that is missing.

If FFmpeg is not on the PATH, point to it with any of these:
- `--ffmpeg C:\tools\ffmpeg\bin` (a file or a folder)
- the `VRESTORE_FFMPEG` environment variable
- `tools: {ffmpeg: ...}` in the [user config file](#configuration)

`ffprobe` is looked for next to `ffmpeg` first.

### 3. Real-ESRGAN (optional, for upscaling)

Use the **ncnn-vulkan** release, not the Python/PyTorch version of
Real-ESRGAN: the PyTorch version needs an NVIDIA card (CUDA).

1. Download `realesrgan-ncnn-vulkan-20220424-windows.zip` (about 45 MB) from
   the [Real-ESRGAN v0.2.5.0 release](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.5.0).
   There are `-ubuntu` and `-macos` zips too.
2. Unzip it into `%LOCALAPPDATA%\vrestore\tools\realesrgan`. The folder must
   contain `realesrgan-ncnn-vulkan.exe` with the `models` folder next to it:

   ```
   %LOCALAPPDATA%\vrestore\tools\realesrgan\
       realesrgan-ncnn-vulkan.exe
       vcomp140.dll ...
       models\
           realesr-animevideov3-x2.bin / .param
           realesr-animevideov3-x3.bin / .param
           realesr-animevideov3-x4.bin / .param
           realesrgan-x4plus.bin / .param
           realesrgan-x4plus-anime.bin / .param
   ```

vrestore finds it there automatically. To keep it somewhere else, use
`--realesrgan PATH`, the `VRESTORE_REALESRGAN` environment variable, or
`tools: {realesrgan: PATH}` in the user config file. vrestore searches in
this order: configured path, environment variable, the folder above, PATH.

On Linux and macOS, the default folder is `~/.local/share/vrestore/tools/realesrgan`
and `~/Library/Application Support/vrestore/tools/realesrgan`.

Real-ESRGAN picks a GPU by itself. In a PC that also has integrated graphics,
check that it uses the graphics card: the log file of an upscaling run shows
the device, for example `[0 AMD Radeon RX 7800 XT]`. Choose another one with
`--set upscale.gpu=1`.

### 4. Check the installation

```powershell
restore --version
restore --list-presets
restore "C:\Videos\tape.avi" --info
```

`--info` shows what the file contains: codec, size, frame rate, pixel aspect,
audio, and whether the picture is really interlaced. vrestore measures that
with FFmpeg's `idet`, because the file's own flag is often wrong.

---

## Quick start

```powershell
# A VHS capture: deinterlace to 50p, crop, denoise, color, clean up the audio
restore tape.avi -o tape.mp4 --preset vhs

# The same, upscaled 2x with Real-ESRGAN
restore tape.avi -o tape.mp4 --preset vhs --upscale 2

# A Super 8 scan made frame by frame at 25 fps from 18 fps film
restore reel1.avi -o reel1.mp4 --preset film_super8 --film-fps 18

# Look at 10 seconds from 1:30 first, original and restored side by side
restore tape.avi --preset vhs --upscale 2 --preview 1:30

# Or just one frame at 1:30, side by side, as a PNG image (takes seconds)
restore tape.avi --preset vhs --still 1:30

# Print the plan and the FFmpeg commands, without running anything
restore tape.avi -o tape.mp4 --preset vhs --dry-run
```

Each run prints a **processing plan** before it starts. It lists every stage
that runs, its settings, and the picture format after it. This one is for a 45-second
PAL capture:

```
Processing plan
┌─────────────┬───────────────────────────────────────┬─────────────────────────────┐
│ Stage       │ Settings                              │ Output                      │
├─────────────┼───────────────────────────────────────┼─────────────────────────────┤
│ input       │                                       │ 720x576 @ 25 fps, SAR 16:15 │
│ deinterlace │ bwdif, double rate, field order auto  │ 720x576 @ 50 fps, SAR 16:15 │
│             │ -> 50 fps                             │                             │
│ crop        │ 706x564+10+0 (auto + edges)           │ 706x564 @ 50 fps, SAR 16:15 │
│ denoise     │ hqdn3d, medium                        │ 706x564 @ 50 fps, SAR 16:15 │
│ color       │ auto levels linked (0.6), saturation  │ 706x564 @ 50 fps, SAR 16:15 │
│             │ 1.1                                   │                             │
│ upscale     │ Real-ESRGAN realesr-animevideov3 2x,  │ 1506x1128 @ 50 fps          │
│             │ square pixels, BT601 -> BT709, chunks │                             │
│             │ of 500, ~2252 frames, roughly 2 min   │                             │
│             │ on a fast GPU                         │                             │
│ audio       │ aac 44100 Hz, timestamp sync, band    │                             │
│             │ 70-12000 Hz, denoise medium, loudness │                             │
│             │ -> -16 LUFS (measured at run time)    │                             │
│ encode      │ libx264 CRF 18, preset veryfast,      │ tape.mp4                    │
│             │ yuv420p                               │                             │
└─────────────┴───────────────────────────────────────┴─────────────────────────────┘
```

The output is written to `tape.partial.mp4` first, and renamed to `tape.mp4`
only when encoding succeeded. A half-finished file never looks finished.

---

## The window

If you prefer not to type commands, there is a simple window:

```powershell
.\.venv\Scripts\restore-gui.exe
```

You can also double-click `restore-gui.exe` in the `.venv\Scripts` folder,
or drag a video onto it.

1. **Video:** pick a file. *Save as* fills in `<name>-restored.mp4` next to
   it; change it if you like. **Folder…** picks a whole folder instead; see
   [A whole folder of videos](#a-whole-folder-of-videos).
2. **Preset:** pick one; its description is shown underneath.
3. **Settings:** every setting starts at what the preset does, shown as
   **preset: strong**, **preset: off** and so on. The settings are grouped:
   *Clean-up*, *Detail*, *Motion and size*, *Film only*, *Color and tone* and
   *Sound and file*. Pick another value to change one: its name turns blue,
   and the line next to the preset lists everything you changed. **Reset all
   to preset** puts every setting back. Picking another preset keeps your
   changes and shows the new preset's values for the rest. **Save as
   preset…** saves the preset with your changes under a new name (see
   [Configuration](#configuration)) and switches to it.
   The drop-downs match the command-line flags of the same name, and **off**
   really turns a stage off, even when the preset has it on.
4. **Color and tone:** the numbers start at the preset's values, with the
   range next to each one: levels (0-1, 1 = full stretch), black point
   (0-0.5), contrast, gamma and saturation (1 = unchanged; gamma below 1 =
   richer mid-tones), the cast to remove and its strength (0-1), and the
   bottom crop in pixels. Only the numbers you change are passed on, as
   `--set color.contrast=1.2` and so on. Changing a color number turns color
   correction on, and changing Levels turns auto levels on.
5. **Compare frame:** renders the single frame at the *At* time
   with your settings and shows it next to the original in a window inside
   the app. Change a setting and press it again: the same window updates, so
   you can flip through settings quickly. **Save as…** keeps the image; the
   window's own copy is a temporary file.
   **Preview clip:** renders a few seconds from the time you enter, original and
   restored side by side, and opens the result in your video player.
6. **Show plan:** shows what would run, without running it. **Start** does
   the real run. **Stop** ends it, along with FFmpeg and Real-ESRGAN.
   Run it again to continue a stopped upscale.
7. **Info:** shows what the video contains.

The progress bar follows each step and shows an estimate of the time left.
The messages below it are the same as on the command line, including the
processing plan. After a run, **Open result** plays the file.

The **Help** tab (or **F1**) explains every part of the window, every
setting, how to try settings, folder runs, tips for the best result and
common problems.

The window runs the `restore` command with the settings you chose, and shows
the command at the top of the messages. You can copy it to repeat the run
from a terminal or a batch script.

---

## Presets

| Preset | For | Deinterlace | Crop | Denoise | Color | Audio |
|---|---|---|---|---|---|---|
| `default` | Unknown footage | if detected | off | hqdn3d light | off | sync only |
| `vhs` | VHS, S-VHS | 50i → 50p | auto + 10 lines at the bottom | hqdn3d medium | levels, saturation 1.1 | 70–12000 Hz, denoise medium, loudness |
| `hi8` | Hi8, Video8 | 50i → 50p | auto + 8 lines at the bottom | hqdn3d light | levels, saturation 1.05 | 50–15000 Hz, denoise light, loudness |
| `minidv` | MiniDV, Digital8 | 50i → 50p | auto | hqdn3d light | off | high-pass 40 Hz, loudness |
| `film_super8` | Super 8 / 8 mm scans | if detected | auto | nlmeans medium | magenta cast removal, per-channel levels | 80–10000 Hz, denoise medium, loudness |

`film_super8` also turns on deflicker and stabilization. Upscaling,
interpolation and the film speed fix are off in every preset: turn them on
with `--upscale`, `--interpolate` and `--film-fps`.

Any flag overrides the preset: `--preset vhs --denoise light --no-color`.
The full list of settings, with comments, is in
[`src/vrestore/presets/default.yaml`](src/vrestore/presets/default.yaml).
To make your own preset, see [Configuration](#configuration).

---

## Recommended workflow

1. **Look at the file:** `restore tape.avi --info`.
2. **Preview a difficult part:** one with motion, faces, dark areas or a
   scene cut.

   ```powershell
   restore tape.avi --preset vhs --upscale 2 --preview 12:40
   ```

   This writes `tape-preview-12-40.mp4` next to the input: 10 seconds, the
   original on the left and the restored version on the right. Change
   settings and preview again; earlier previews are kept (`-2`, `-3`, …), so
   you can compare them.
   For a quick look at one moment, `--still 12:40` saves that frame as
   `tape-still-12-40.png`, original and restored side by side. It takes a few
   seconds, so it is the fastest way to compare settings (see
   [About the still frame](#about-the-still-frame)).
3. **Check the plan** of the full run with `--dry-run`, especially the time
   estimate on the upscale row.
4. **Run it.** If it is interrupted, run the same command again with `-y`;
   see [Long runs](#long-runs-interruptions-and-temporary-files).
5. **More tapes of the same kind?** Restore the whole folder with the same
   settings; see [A whole folder of videos](#a-whole-folder-of-videos).

## A whole folder of videos

Give a folder instead of a file, and vrestore restores every video in it, one
after another, with the same settings:

```powershell
restore "D:\Tapes\1995" --preset video8-1995
```

- **Where the results go:** a `restored` folder inside it, for example
  `D:\Tapes\1995\restored\tape1.mp4`, each with its own `.restore.log`.
  Choose another folder with `-o "E:\Restored"`; it cannot be the folder of
  the originals.
- **Which files:** the videos directly in the folder (not in subfolders),
  sorted by name: `.avi .mp4 .mkv .mov .m4v .mpg .mpeg .dv .vob .wmv .ts .m2ts`.
  vrestore's own files are left out: `-restored` results (also renamed ones
  such as `tape-restored-best.mp4`), previews and stills. Two videos with the
  same name (`tape.avi`, `tape.mov`) are saved as `tape-avi.mp4` and
  `tape-mov.mp4`.
- **Finished videos are skipped,** so a stopped folder run continues where it
  left off when you start it again. Add `-y` to redo them all.
- **A video that fails does not stop the others.** At the end a table lists
  every video as done, skipped or failed, with the time it took and the
  reason for a failure. The run then ends with an error if any failed.
- Try the settings on one of the videos first (`--still`, `--preview`):
  those work on a single file only, as do `--info` and `--log-file`.
  `--start` and `--duration` apply to every video.

In the window, press **Folder…** next to *Browse…*. *Save as* becomes the
output folder, the number of videos is shown next to it, and the status line
shows which video is being worked on ("File 2 of 7: tape2.avi"). **Redo
finished videos** is the same as `-y`. **Stop** ends the whole run, and
**Open result** opens the output folder.

### About the preview

- The clip is 10 seconds; change it with `--duration 30`.
- The output name can be given with `-o` as usual.
- The original side is shown the way a player would show it:
  - deinterlaced if the source is interlaced;
  - at the same speed and frame rate as the restored side;
  - scaled to the same height with the right aspect ratio.
- Cropping is not copied to the original side, so you can see what was cut
  off.
- Crop detection, stabilization and loudness are measured on the preview
  clip only. The full run measures the whole file, so it can differ slightly.
- The labels need a font. vrestore uses Arial or Segoe UI on Windows and
  DejaVu Sans on Linux. You can choose a different one with
  `--set preview.font=C:/Windows/Fonts/calibri.ttf`, or turn them off with
  `--set preview.labels=false`.

### About the still frame

`--still TIME` saves one frame as a PNG image with the same side-by-side
layout, labels and font settings as the preview.

- Some filters use neighbouring frames: temporal denoising, auto levels,
  interpolation and stabilization. So vrestore renders the 2 seconds before
  the chosen time and half a second after it, and keeps only the frame at
  TIME. The picture matches what the full run shows at that moment.
- The output defaults to `INPUT-still-MM-SS.png` next to the input (earlier
  ones are kept as `-2`, `-3`, …); `-o` must end in `.png`.
- No sound and no log file are written. `--start`, `--duration` and
  `--preview` cannot be combined with it.
- With `--upscale`, Real-ESRGAN still processes the whole 2.5 seconds, so a
  still with `realesrgan-x4plus` takes over a minute.
- A wide picture is scaled down to `preview.max_width` (3840 by default).

---

## The stages in detail

The stages always run in this order: deinterlace, film speed fix, crop,
deflicker, stabilize, denoise, color, interpolate, upscale, clarity, sharpen,
frame rate, audio, encode. A stage that has nothing to do is skipped and does not show
up in the plan.

### Deinterlace

Tape is interlaced: each frame holds two half-pictures (fields) taken 1/50 s
apart. vrestore uses `bwdif`:

- `send_field` (the preset default) makes one frame per field, so 25i becomes
  50p and motion stays as smooth as on a TV.
- `--single-rate` makes 25p instead. Files are smaller and upscaling is twice
  as fast, but motion is less fluid.

`--deinterlace auto` (the default) only deinterlaces when `idet` finds
interlacing. Use `on` to force it, or `off` to keep the video interlaced; it
is then encoded as interlaced H.264. `--field-order tff|bff` overrides the
detected field order. DV is normally bottom field first, most analog
captures top field first.

### Film speed fix

Super 8 is usually shot at 18 fps (some at 16 or 24). Transfers often get this
wrong in one of two ways:

- **`--speed-fix retime`** (the default): a frame-by-frame scanner saved every
  film frame as one video frame at 25 or 30 fps, so the film plays too fast.
  vrestore re-times the frames to the film rate, and the video gets longer.
  The audio, if any, is slowed down to match, keeping its pitch.
- **`--speed-fix decimate`**: a camcorder filmed a projector, so the speed is
  right but film frames appear twice. The duplicates are dropped.

Turn it on with `--film-fps 18`. `--target-fps` sets the output rate:
- `source` (the default) gives 25 fps again, by repeating frames;
- `film` keeps 18 fps;
- or give a number.

Stabilization, denoising and upscaling run on the unique film frames only,
before any frames are repeated. Combined with `--interpolate double`, the
repeated frames are replaced by real in-between frames (18 → 50 fps).

### Crop

Finds the black borders of the capture with `cropdetect` at several points
in the file, then adds fixed edges. The VHS preset removes 10 lines at the
bottom, where head-switching noise appears.

| Setting | Effect |
|---|---|
| `--crop auto` | Detect borders, plus the preset's edges |
| `--crop off` | No cropping |
| `--crop 704:560:8:4` | An exact W:H:X:Y box |
| `--set crop.bottom=12` | Change an edge |
| `--set crop.fill=pad` | Put black borders back to the original size |
| `--set crop.fill=scale` | Stretch back to the original size |

### Deflicker

Evens out the brightness pumping of film (`deflicker`, 5-frame average).
It is on in `film_super8`; turn it on or off with `--deflicker` /
`--no-deflicker`.

### Stabilize

Two-pass `vid.stab`: first the camera motion is analyzed, then the picture is
moved against the shake.
- `optzoom` zooms in just enough to hide the moving borders.
- `--set stabilize.smoothing=20` gives a smoother, floatier result.
- `--set stabilize.tripod=true` locks the picture to the first frame.

The analysis is saved, so a repeated or interrupted run skips it. Turn
stabilization on with `--stabilize`; it is on in `film_super8`.

### Denoise

- `hqdn3d` is fast and good for tape noise.
- `nlmeans` keeps more detail and handles film grain better. It is used by
  `film_super8`; choose it with `--denoise-method nlmeans`.

`nlmeans` runs on the GPU when it can, through FFmpeg's `nlmeans_vulkan`.
- **Speed:** about 106 SD frames per second on an RX 7800 XT, against 8.9 on
  the CPU.
- **Quality:** it denoises as well as the CPU filter. On a test clip with
  added noise it came 37.1 dB close to the clean original, against 34.8 dB
  for the CPU filter. The two results are near-identical (43.7 dB apart
  after the whole `film_super8` chain).
- **`--denoise-device auto`** (the default) first does a tiny test run on the
  GPU. If that fails (no Vulkan driver, an FFmpeg without `nlmeans_vulkan`),
  `nlmeans` runs on the CPU and the log says why.
- **`--denoise-device vulkan`** makes that an error instead.
  `--denoise-device cpu` always uses the CPU.
- **Which GPU:** `--set denoise.gpu=1` picks the Vulkan device. By default,
  FFmpeg chooses.
- The plan says "nlmeans on the GPU (Vulkan)" when it is used.

`hqdn3d` always runs on the CPU; it is fast anyway.

Strength is `--denoise off|light|medium|strong`. Fine-tune with, for
example, `--set denoise.params.luma_tmp=4`.

Do not over-denoise before upscaling. Real-ESRGAN invents texture on top of
very smooth pictures, and faces can start to look painted.

### Color

| Flag | Effect |
|---|---|
| `--auto-levels` | Stretches dull, low-contrast pictures to the full range, averaged over time so the picture does not pump. The tape presets keep the color channels linked, which fixes contrast but keeps the color balance. `film_super8` stretches each channel on its own, which brings faded dyes back. |
| `--cast magenta` | Removes the magenta/red drift of faded Ektachrome. Also `red`, `green`, `blue`. |
| `--white-balance grayworld` | Automatic white balance. |
| `--white-balance 5500` | A color temperature in Kelvin; lower is warmer. |
| `--saturation 1.2` | Color strength (1 = unchanged). |
| `--no-color` | Turns off the preset's color correction. |

Black and white points, brightness, contrast and gamma are under `color.` in
the preset files.

### Frame interpolation

`--interpolate double` makes real in-between frames with motion-compensated
`minterpolate`, instead of repeating frames:
- 25p becomes 50p;
- with the film speed fix, 18 fps film becomes 50 fps;
- `--interpolate 59.94` sets an exact rate.

Scene cuts are detected, so two shots are never morphed into each other.

On a test pan, the made-up frames came out at 34 dB PSNR against the real
frames, compared with 25 dB for repeated frames.

**Interpolation can warp.** Fast motion, rain, fences and objects crossing
each other can turn into wobbly smears. Always `--preview` a busy part
first. `--interpolate-mode blend` cross-fades instead: it is softer but never
warps.

Interpolating already-deinterlaced 50p tape to 100p is rarely worth it.
vrestore warns above 60 fps.

### Upscale (Real-ESRGAN)

`--upscale 2|3|4` runs Real-ESRGAN on the GPU. Three models are available:

| `--upscale-model` | Scales | Speed (SD, RX 7800 XT) | Character |
|---|---|---|---|
| `realesr-animevideov3` (default) | 2, 3, 4 | 15.5 frames/s at 2× | Fast. Clean and a little smooth; good for tape. |
| `realesrgan-x4plus` | 4 | 0.64 frames/s | More detail and texture. About **25× slower**. |
| `realesrgan-x4plus-anime` | 4 | 1.95 frames/s | For drawn/animated material. |

The 4×-only models run at 4× and are then scaled down to the requested
factor.

**How it works:**
1. FFmpeg decodes the video through the stages before the upscale, and writes
   PNG frames in chunks of 500 (`--chunk-frames`).
2. Real-ESRGAN upscales one chunk while the previous one is encoded to a
   near-lossless intermediate.
3. The final pass joins the intermediates and adds the audio.

Finished chunks are recorded, so an interrupted upscale continues where it
stopped (see [Long runs](#long-runs-interruptions-and-temporary-files)).

**Things to know:**

- **Pixels are made square.** SD video has non-square pixels (PAL 720×576 is
  shown 768 wide). The upscaled output gets square pixels and the right
  shape on every player. Turn this off with `--set upscale.square_pixels=false`.
- **HD color tags are added.** Output 720 lines or taller is converted to the
  BT.709 color matrix and tagged as such, so colors do not shift on HD
  players.
- **GPU memory:** if Real-ESRGAN runs out of GPU memory, lower the tile size
  with `--set upscale.tile=256`.
- **Picking a GPU:** use `--set upscale.gpu=0` (or 1, …).
- **Choosing a factor:**
  - VHS is soft, and 2× is plenty: 4× only adds invented detail.
  - MiniDV upscales well.
  - Super 8 grain can be smoothed away, so preview first.

### Clarity

Off in every preset; turn it on with `--clarity light|medium|strong`. It
raises the contrast between neighbouring areas (a face against a wall, a shirt
against a chair) with a wide, gentle unsharp mask on the brightness. The
picture looks punchier and more like newer video, but no detail is added.

- Amounts 0.3 / 0.45 / 0.6 with a 13×13 kernel in SD. It works within about
  4 pixels of an edge, wider than sharpen's 1 pixel. Smaller pictures get a
  smaller kernel; 13×13 is FFmpeg's limit, so in HD the effect is finer.
- Above about 0.8 (`--set clarity.params.luma_amount=0.9`) bright clothes get
  dark halos and the picture turns crunchy.
- It runs at the final size, after upscaling and before sharpening: clarity
  for the shapes, sharpen for the fine edges. Use both for the strongest look.
- A little more overall contrast suits it, e.g. `--set color.contrast=1.08`.

### Sharpen

Off in every preset; turn it on with `--sharpen light|medium|strong`. It
makes edges crisper at the final picture size, after interpolation and
upscaling, and touches only the brightness: sharpening tape color only brings
out color noise.

- `--sharpen-method cas` (the default) is AMD's contrast-adaptive
  sharpening. It sharpens edges more than flat areas, so leftover noise
  stays quieter. The levels are strength 0.6 / 0.8 / 0.9. Above 0.95 the
  filter breaks into a pattern of artifacts, so keep `sharpen.params.strength`
  below that.
- `--sharpen-method unsharp` is the classic unsharp mask (5×5 amount 0.6,
  7×7 amount 1.0, 7×7 amount 1.4). It sharpens everything evenly, noise
  included, and leaves wider halos.

Sharpening cannot bring back detail the tape or a low-bitrate capture never
had; it makes the existing edges stand out. Denoise first (the presets do),
or the noise is sharpened too. With `--upscale` it is often not needed:
Real-ESRGAN already sharpens. Costs almost nothing in speed.

### Audio

The audio is always taken straight from the source and processed in the
final pass:

- **Sync:** `aresample=async=1` absorbs the drift and gaps typical of tape
  captures, so lips stay in sync. This is on in every preset.
- **High-pass / low-pass:** removes hum and rumble below, and hiss above,
  what the tape can carry. Use `--highpass 70` and `--lowpass 12000`; `0`
  turns either off.
- **`--audio-denoise light|medium|strong`:** FFT noise reduction (`afftdn`)
  that adapts to the noise floor.
- **`--loudnorm`:** two-pass EBU R128 normalization to `--target-lufs`
  (default −16, a common level for online video) with a −1.5 dBTP peak
  ceiling. The loudness is measured first, then applied in one linear gain,
  so quiet and loud scenes keep their balance. A silent track (most Super 8)
  is detected and left alone.
- **`--no-audio`:** drops the track.

### Encode

| Option | Values |
|---|---|
| `--codec` | `h264` (default, plays everywhere) or `h265` (smaller files, tagged `hvc1` so Apple devices play it) |
| `--quality standard` | x264 CRF 18, preset veryfast |
| `--quality best` | x264 CRF 16, preset slower; with x265, CRF 18 in 10-bit |
| `--crf` / `--encoder-preset` | Override either value |
| Audio | AAC 192 kbit/s (256 with `--quality best`); FLAC/ALAC/PCM with `--set encode.audio_codec=flac` in MKV |

The output type follows the file name: `.mp4`, `.m4v`, `.mov` or `.mkv`.
Metadata such as the creation date is copied from the source.

---

## Speed and disk space

Measured on a 20-second PAL clip (720×576, 25 fps) on a Ryzen 7 9800X3D
with a Radeon RX 7800 XT. "× real time" means how many seconds of video are done
per second; below 1 is slower than real time.

| Run | × real time | 45-min tape |
|---|---|---|
| `vhs` (deinterlace to 50p, crop, hqdn3d, color, audio) | 5.0× | 9 min |
| `vhs --quality best` (x264 preset slower) | 3.3× | 14 min |
| `vhs --stabilize` | 2.6× | 18 min |
| `minidv --interpolate double` (25p → 50p) | 0.9× | 50 min |
| `film_super8` (deflicker, stabilize, nlmeans on the GPU, 25p) | 1.9× | 24 min |
| `vhs --denoise-method nlmeans` (on the GPU, 50p) | 1.6× | 28 min |
| `film_super8 --denoise-device cpu` | 0.33× | 2.3 h |
| `vhs --upscale 2` (animevideov3, 50p) | 0.32× | 2.3 h |
| `vhs --denoise-method nlmeans --denoise-device cpu` (50p) | 0.11× | 7 h |

- **Upscaling** is limited by the GPU: about 15.5 upscaled SD frames per
  second at 2×. Deinterlacing to 50p doubles the frames to upscale;
  `--single-rate` halves the time.
- **`realesrgan-x4plus`** does 0.64 frames per second: a 45-minute tape at 50p
  takes about **2.5 days**. At 25p it is still more than a day.
- **`nlmeans`** is 6–14× faster end to end on the GPU than on the CPU, where
  it is by far the slowest filter.
- **Motion interpolation** runs on the CPU at about 45 frames per second in
  SD, and about 10 in HD. That is why vrestore interpolates before the
  upscale, not after.

The plan table shows a time estimate for the upscale before anything runs.

**Temporary disk space for upscaling:** about two chunks of input and output
PNG frames at a time.

| Upscale | Temporary space |
|---|---|
| SD at 2× | about 2.7 GB |
| SD at 4× | about 8.6 GB |

Use `--chunk-frames 200` for less, or `--work-dir D:\temp` for a bigger
drive. vrestore warns before it starts if there is not enough room for the
frames.

The upscaled chunks are kept as near-lossless video (H.264 CRF 10) until the
final pass. At 2× from 50p SD, that is about 3 MB per second of video: roughly
8 GB for a 45-minute tape, on top of the finished file (about 2.3 GB).

---

## Configuration

Settings come from four layers; each one overrides the one before:

1. **The preset** (`--preset vhs`, or a path: `--preset C:\my\tape.yaml`).
2. **The user config file**:
   - Windows: `%LOCALAPPDATA%\vrestore\config.yaml`
   - Linux: `~/.config/vrestore/config.yaml`
   - macOS: `~/Library/Application Support/vrestore/config.yaml`

   It applies to every run, so it is a good place for tool paths and
   personal defaults.
3. **Flags** such as `--denoise light`.
4. **`--set KEY=VALUE`** for any setting, for example
   `--set stabilize.smoothing=20` or `--set encode.tune=grain`.
   It can be given several times.

Example `config.yaml`:

```yaml
tools:
  ffmpeg: C:\tools\ffmpeg\bin\ffmpeg.exe
  realesrgan: D:\AI\realesrgan
encode:
  codec: h265
upscale:
  gpu: 0
```

**Your own presets:** the quickest way is to choose a preset, change what
you like, and save the result as a new preset: **Save as preset…** in the
window, or on the command line:

```powershell
restore --preset vhs --denoise light --saturation 1.2 --save-preset grandma-vhs --description "Grandma's VHS tapes"
```

This writes `grandma-vhs.yaml` with all the settings of `vhs` plus your
changes, and runs nothing. Add `-y` to replace a preset of the same name.

Presets are `.yaml` files in the `presets` folder next to `config.yaml`
(`%LOCALAPPDATA%\vrestore\presets\`), so you can also write or edit one by hand. It shows up in
`--list-presets`. A preset with the same name as a built-in one replaces it.
Start from a copy of a built-in preset in
[`src/vrestore/presets/`](src/vrestore/presets/).

Every setting is checked before a run starts. A typo or an out-of-range
value gives an error that names the setting and the file it came from.

---

## Long runs, interruptions and temporary files

- **Temporary files** go to `.vrestore-work\<output name>\` next to the output,
  or to `--work-dir`. They are deleted after a successful run, unless you use
  `--keep-temp`.
- **Interrupting** a run (Ctrl+C, a crash, a power cut) keeps the temporary
  files. Run the **same command** again, adding `-y` if needed, and vrestore
  reuses what is finished:
  - upscaled chunks: only the remaining frames are upscaled;
  - the stabilization analysis;
  - the loudness measurement.

  Results are only reused if they would come out the same: a changed
  setting, input file or time range starts that part again.
- **The log** of each run is written next to the output, as
  `<output>.restore.log`. It holds every FFmpeg command and FFmpeg's own
  messages, even without `--verbose`. Change its location with `--log-file`.
- **Part of a file:** `--start 1:30 --duration 60` processes one minute.
- **Exit codes:** 0 = success, 1 = error (the message says what to do),
  130 = interrupted.

---

## Command reference

```
restore INPUT [-o OUTPUT] [options]
```

INPUT is a video file or a folder of videos (see
[A whole folder of videos](#a-whole-folder-of-videos)).

Times are given in seconds (`90`) or as `[HH:]MM:SS` (`1:30`, `1:02:03.5`).
Run `restore --help` for the full list.

**General**

| Option | |
|---|---|
| `-o, --output PATH` | Output file: `.mp4`, `.mkv`, `.mov`, `.m4v`; for a folder, the output folder (default `restored` inside it) |
| `-p, --preset NAME\|FILE` | Preset (default `default`) |
| `--preview TIME` | Side-by-side clip from TIME (10 s or `--duration`) |
| `--still TIME` | One side-by-side frame at TIME, saved as a PNG |
| `--start TIME`, `--duration TIME` | Process only part of the input |
| `--dry-run` | Print the plan and FFmpeg commands, run nothing |
| `--info` | Show what the input contains |
| `--list-presets` | List presets |
| `--save-preset NAME`, `--description TEXT` | Save the preset with your changes as a new preset; runs nothing |
| `--set KEY=VALUE` | Override any setting (repeatable) |
| `-y, --overwrite` | Replace an existing output; for a folder, redo videos already restored |
| `-v, --verbose` | Debug output and FFmpeg's log on screen |
| `--log-file PATH`, `--work-dir PATH`, `--keep-temp` | Log and temporary files |
| `--ffmpeg PATH`, `--ffprobe PATH`, `--realesrgan PATH` | Tool locations (file or folder) |

**Picture**

| Option | |
|---|---|
| `--deinterlace auto\|on\|off` | Deinterlace when detected / always / never |
| `--single-rate` / `--double-rate` | 25p/30p instead of 50p/60p |
| `--field-order auto\|tff\|bff` | Override the detected field order |
| `--film-fps FPS` | Film speed fix: the rate the film was shot at |
| `--speed-fix retime\|decimate` | Frame-by-frame scan / projector capture |
| `--target-fps source\|film\|FPS` | Output rate after the speed fix |
| `--crop auto\|off\|W:H:X:Y` | Border cropping |
| `--deflicker` / `--no-deflicker` | Film flicker removal |
| `--stabilize` / `--no-stabilize` | Two-pass stabilization |
| `--denoise off\|light\|medium\|strong` | Denoise strength |
| `--denoise-method hqdn3d\|nlmeans` | Fast / detail-preserving |
| `--denoise-device auto\|cpu\|vulkan` | Where `nlmeans` runs (auto = GPU if it works) |
| `--color` / `--no-color` | The preset's color correction |
| `--auto-levels` / `--no-auto-levels` | Level stretching |
| `--saturation N` | 0–3, 1 = unchanged |
| `--white-balance off\|grayworld\|KELVIN` | White balance |
| `--cast none\|magenta\|red\|green\|blue` | Color cast removal |
| `--clarity off\|light\|medium\|strong` | Local contrast (punchier, no added detail) |
| `--sharpen off\|light\|medium\|strong` | Sharpening (brightness only) |
| `--sharpen-method cas\|unsharp` | Adaptive / classic unsharp mask |
| `--interpolate off\|double\|FPS` | Frame interpolation |
| `--interpolate-mode motion\|blend` | Sharp but may warp / soft, never warps |
| `--upscale 0\|2\|3\|4` | Real-ESRGAN factor |
| `--upscale-model NAME` | `realesr-animevideov3`, `realesrgan-x4plus`, `realesrgan-x4plus-anime` |
| `--chunk-frames N` | Frames per upscale chunk |

**Audio and encoding**

| Option | |
|---|---|
| `--no-audio` | Drop the audio |
| `--audio-denoise off\|light\|medium\|strong` | Audio noise reduction |
| `--loudnorm` / `--no-loudnorm` | EBU R128 normalization |
| `--target-lufs N` | Loudness target (default −16) |
| `--highpass HZ`, `--lowpass HZ` | Band limits; 0 = off |
| `--codec h264\|h265` | Video codec |
| `--quality standard\|best` | Encoder quality level |
| `--crf N`, `--encoder-preset NAME` | x264/x265 overrides |

---

## Troubleshooting

**"FFmpeg (ffmpeg.exe) was not found on PATH"** — Open a new terminal after installing FFmpeg, so the
PATH is updated. Otherwise use `--ffmpeg PATH`.

**"Your FFmpeg build … is missing: filters: vidstabdetect, vidstabtransform"** —
The FFmpeg build lacks vid.stab. Install the full build (`winget install Gyan.FFmpeg`),
or run without `--stabilize`.

**"Real-ESRGAN … not found"** or **"model … not found"** — Check that the
`models` folder sits next to `realesrgan-ncnn-vulkan.exe`; see
[installation step 3](#3-real-esrgan-optional-for-upscaling). The error lists
the models that are there.

**"GPU denoising unavailable (…): nlmeans runs on the CPU"** — The test run
of `nlmeans_vulkan` failed; the reason is in brackets.
- Update the GPU driver.
- Check that the FFmpeg build has the filter: `ffmpeg -filters` should list
  `nlmeans_vulkan`.
- `No such device` means the `denoise.gpu` index does not exist.

**Real-ESRGAN fails or is very slow:**
- Update the GPU driver.
- Check in the log which GPU it used; integrated graphics are slow. Pick the
  graphics card with `--set upscale.gpu=0` or `1`.
- Lower the tile size with `--set upscale.tile=256` if the GPU runs out of
  memory.

**The picture looks combed (horizontal lines on motion)** — Interlacing was
not detected. Use `--deinterlace on`. If the motion then jitters back and
forth, the field order is wrong: try `--field-order bff`.

**"Combing without a consistent field order"** — `idet` found combing but no
clear field order. This is typical of noisy or progressive footage: it is
treated as progressive. Override with `--deinterlace on`.

**The film plays too fast** — Use `--film-fps 18` (or 16/24). If every frame
appears twice, add `--speed-fix decimate`.

**Faces look waxy after upscaling** — Lower `--denoise`, or try
`--upscale-model realesrgan-x4plus` (slow). Upscaling cannot recover detail
that was never recorded.

**Wobbly shapes after `--interpolate`** — Use `--interpolate-mode blend` or
leave interpolation off.

**Audio and video drift apart** — `audio.sync` is on by default. Check the log
for warnings, and compare against `--set audio.sync=false`.

**"… already exists. Use --overwrite (-y) to replace it."** — Add `-y`. Previews never overwrite; they
get a new name.

For anything else, run with `-v` and read the `.restore.log` next to the
output. It has the exact FFmpeg commands, which you can run by hand.

---

## A downloadable app for others

To give vrestore to someone who has no Python or FFmpeg, build the Windows
app: an installer and a zip, each with the window, the command line and
FFmpeg inside.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[build]"
.\.venv\Scripts\python.exe packaging\build_windows.py
```

This takes about a minute and writes two files to `dist\`:

- **`vrestore-setup.exe`** (about 145 MB): the installer. It installs for the
  current user only (no administrator prompt) into
  `%LOCALAPPDATA%\Programs\vrestore`, adds a Start menu entry and, if
  ticked, a desktop icon, and appears in Settings → Apps for uninstalling. A
  newer one installs over the old version. It is made with
  [Inno Setup](https://jrsoftware.org/isinfo.php) 6 from
  `packaging\vrestore.iss`; install that once with
  `winget install JRSoftware.InnoSetup` (without it, only the zip is made).
  Its name has no version number, so the link
  `https://github.com/jaakkotyy/vrestore/releases/latest/download/vrestore-setup.exe`
  always gets the newest release.
- **`vrestore-<version>-windows.zip`** (about 210 MB; 510 MB unzipped): the
  same app to unzip and run without installing.

Both hold the same `vrestore` folder:

| File | |
|---|---|
| `vrestore.exe` | The window |
| `restore.exe` | The command line; the window runs it for every job |
| `_internal\` | Python and the libraries |
| `ffmpeg\` | `ffmpeg.exe` and `ffprobe.exe`, with FFmpeg's `LICENSE` and `README.txt` |
| `READ ME FIRST.txt` | How to start and use it, for the person you give it to |
| `LICENSE.txt` | vrestore's MIT licence |

- **FFmpeg** is copied from the FFmpeg vrestore uses on your PC (it must be a
  build that ships its `LICENSE`, such as the Gyan "full" build). The packaged
  app uses its own `ffmpeg` folder before anything on PATH.
- **Real-ESRGAN is not included.** Without it, Upscale is greyed out with a
  hint. It can be added later by unzipping it into
  `%LOCALAPPDATA%\vrestore\tools\realesrgan` (the Help tab explains how).
- The build script checks the result before zipping: the packaged
  `restore.exe` must start, list the presets and read a video with the
  bundled FFmpeg while FFmpeg is removed from PATH.
- **Windows only**, 64-bit Windows 10 or 11. A Mac version would have to be
  built on a Mac.
- The app is **not code-signed**, so Windows shows "Windows protected your
  PC" the first time; *More info* → *Run anyway* starts it.
- Presets and settings live in the user's own `%LOCALAPPDATA%\vrestore`, not
  in the app folder, so a newer zip can replace the old folder without
  losing them. To share a preset, send its `.yaml` file.
- **Licences:** vrestore is MIT (`LICENSE.txt`); FFmpeg is GPL; its licence and the list of its components
  with links to their source code are in the `ffmpeg` folder, and
  `READ ME FIRST.txt` names the third-party parts.

Build files are in [`packaging/`](packaging/): `vrestore.spec` (PyInstaller:
two programs sharing one folder), `vrestore.iss` (the installer),
`build_windows.py`, the two entry scripts, and `READ ME FIRST.txt`.

To publish a new version: raise `version` in `pyproject.toml` and
`src/vrestore/__init__.py`, build, then upload both files as a GitHub release:

```powershell
gh release create v0.2.0 dist\vrestore-setup.exe dist\vrestore-0.2.0-windows.zip --title "vrestore 0.2.0"
```

---

## Development

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
```

- **Unit tests** (`tests/unit`) check planning, filter graphs, the CLI and the
  chunk engine without running FFmpeg.
- **Integration tests** (`tests/integration`, marked `integration`) generate
  test clips and run the real FFmpeg. They check the results: frame counts,
  durations, A/V sync, color, loudness, PSNR of interpolated frames, the
  sync of the two preview halves, and resuming after a simulated crash.
  - They are skipped if `ffmpeg` and `ffprobe` are not on the PATH. Point to
    them with `VRESTORE_FFMPEG` / `VRESTORE_FFPROBE`.
  - Upscaling tests use a stand-in for Real-ESRGAN
    (`tests/integration/fake_esrgan.py`), so they need no GPU. One test uses
    the real binary when it is installed.
- Run only the fast tests with `pytest -m "not integration"`.

**Code layout** (`src/vrestore`):

| Module | Role |
|---|---|
| `cli.py` | Flags → config overrides, runs the pipeline |
| `gui.py` | The tkinter window; runs the CLI with `--machine` (plain log lines and JSON progress) |
| `help_text.py` | The window's Help tab topics |
| `batch.py` | Folder runs: which files, output names |
| `config.py` | All settings (Pydantic models) |
| `presets.py`, `presets/*.yaml` | Preset loading, merging and saving (`--save-preset`) |
| `probe.py`, `media.py` | ffprobe + idet analysis; the `StreamFormat` passed between stages |
| `stages/` | One module per stage. A stage reports its output format and returns FFmpeg filters, or, for Real-ESRGAN, a job that runs outside the filtergraph. |
| `pipeline.py` | Fuses the stages into FFmpeg commands, and runs jobs and commands |
| `chunks.py` | PNG stream splitting, the chunk manifest, concat lists |
| `preview.py` | The side-by-side preview |
| `ffmpeg/` | Command building, filtergraph escaping, a runner with progress parsing |

---

## Roadmap

Phase 1, the command-line tool described here, is complete. Planned next:

- **Automatic format detection:** suggest the preset from the file
  (DV codec → `minidv`, 18 fps cadence → film, and so on).
- **RIFE frame interpolation** on the GPU (rife-ncnn-vulkan). It is sharper
  than `minterpolate` and warps less. The `interpolate.method: rife` setting
  is already reserved.
- **Face restoration** (GFPGAN/CodeFormer via ncnn or ONNX DirectML, without
  CUDA).
- **Dust and scratch removal** for film.
- **Colorization** of black-and-white footage.
- **A richer interface:** the preview clip shown inside the window.

---

## License

vrestore is released under the [MIT License](LICENSE). The downloadable
Windows app also contains FFmpeg, which is under the GNU GPL version 3; its
licence and the list of its components are in the app's `ffmpeg` folder.
