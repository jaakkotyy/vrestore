"""The Help tab's topics: everything a user of the window needs to know.

Each topic is (title, text). The text uses a tiny markup that gui.py renders:
"# " starts a heading, "- " a bullet, **bold** and `code` work inside a line,
and an empty line starts a new paragraph.
"""

from __future__ import annotations

TOPICS: list[tuple[str, str]] = [
    ("Getting started", """
vrestore cleans up digitized home video: VHS, Hi8 and Video8 tapes, MiniDV, and Super 8 film scans. It removes \
interlacing lines, noise and color casts, evens out the sound, and can make the motion smoother and the picture \
bigger. It never changes your original file.

# Five steps
- **1. Choose the video.** Press **Browse…** next to *Video or folder*. *Save as* fills in a name like \
`tape-restored.mp4` next to it; change it if you like.
- **2. Choose a preset** that matches the source (see *Presets*). Its description is shown underneath.
- **3. Try it.** Type a time in **At** (for example `1:30`) and press **Compare frame**: one picture of the \
original next to the restored one appears in a few seconds.
- **4. Adjust** any setting and press **Compare frame** again. Settings you change turn **blue**.
- **5. Press Start.** The progress bar shows each step and the time left. **Open result** plays the file when \
it is done.

# Good to know
- Nothing you do in this window changes the original video.
- **Show plan** lists every step that will run, without running anything.
- The messages at the bottom are the same as on the command line, and the first line shows the exact \
`restore` command, so you can repeat a run from a terminal.
- Press **F1** at any time to come back to this help.
"""),
    ("Presets", """
A preset is a ready-made set of settings for one kind of source. Pick the one closest to your video, then \
change single settings if needed.

# Built-in presets
- **default:** unknown footage. Only removes interlacing when it finds it, light denoising, no color changes.
- **vhs:** VHS and S-VHS. Deinterlaces to smooth 50 frames per second, crops the noisy bottom lines, medium \
denoising, livelier levels and color, cleaner and even sound.
- **hi8:** Hi8 and Video8 tapes. Like vhs, but lighter: these tapes are sharper and less noisy.
- **minidv:** MiniDV and Digital8. Already clean and digital: deinterlace, crop, light denoising and even sound; no color changes.
- **film_super8:** Super 8 / 8 mm film scans. Removes the magenta cast of faded film, steadies the picture, \
evens out flicker, stronger denoising.

# Save your own preset
When you have found settings you like, press **Save as preset…** next to *Reset all to preset*. Give it a name \
(letters, numbers, - and _, for example `grandma-vhs-1992`) and a description, and press **Save**. The new preset \
holds the preset you started from with all your changes, and the window switches to it at once. From then on it \
is in the preset list like the others, also for folder runs and on the command line.

Saving under a name you already used asks before replacing it. Using the name of a built-in preset (such as \
`vhs`) makes your version replace the built-in one.

# Where your presets live
Your own presets are `.yaml` files in `%LOCALAPPDATA%\\vrestore\\presets`. They appear in the list like the \
built-in ones; one with the same name as a built-in preset replaces it. For example, **video8-1995** is a preset \
tuned for the 1995 Video8 test tape.

They are plain text: you can also edit them in Notepad, share them with a friend, or delete one to remove it \
from the list. To start one by hand, copy a built-in preset from the program's `src\\vrestore\\presets` folder \
into that folder, rename it and change the values. Every setting in it is checked before a run, and a typo gives an error that names it.

# Settings for every run
`%LOCALAPPDATA%\\vrestore\\config.yaml` applies to every run, on top of the preset. It is the place for tool \
locations, such as where Real-ESRGAN is.
"""),
    ("How the settings work", """
Every drop-down starts at what the preset does, shown as **preset: strong**, **preset: off** and so on. You only \
need to touch the settings you want to change.

- **Change a setting:** pick another value. Its name turns **blue**, and the line next to the preset lists \
everything you changed, for example *Changed from the preset: Sharpen, Gamma*.
- **off** really turns a step off, even when the preset has it on.
- **Reset all to preset** puts every setting back to the preset's own values.
- **Picking another preset** keeps your changes and shows the new preset's values for everything else.
- **Save as preset…** keeps your changes as a new preset of your own (see *Presets*).
- Greyed-out settings do not apply right now, for example the upscale model while Upscale is off.

The settings are grouped by what they do: *Clean-up*, *Detail*, *Motion and size*, *Film only*, *Color and \
tone*, and *Sound and file*. Each group has its own topic in this help.

The steps always run in this order, whatever the order on screen: deinterlace, film speed, crop, deflicker, \
stabilize, denoise, color, interpolate, upscale, clarity, sharpen, frame rate, sound.
"""),
    ("Clean-up", """
# Deinterlace
Tape and DV video is interlaced: each frame holds two half-pictures taken 1/50 s apart, which shows as comb-like \
lines on anything that moves. Deinterlacing turns every half-picture into a full frame, so 50i becomes smooth 50p.
- **auto:** only when the video is interlaced. vrestore checks this itself.
- **on:** always, even if the check says the video is not interlaced. Use it if you still see comb lines.
- **off:** never.

# Stabilize
Smooths out a shaky hand-held camera. It analyses the motion first, so it takes about twice as long. It zooms in a \
little to hide the moving edges. Use it for shaky footage only; a steady picture does not gain anything.

# Denoise
Removes the grain and snow of tape and film.
- **light / medium / strong:** how much. Strong noise reduction makes faces look waxy and smooth, so start light.
- **using hqdn3d:** fast, works across frames. Good for tape.
- **using nlmeans:** keeps more fine detail at the same amount of noise removed. It runs on the graphics card \
(Vulkan), where it is fast; without a working GPU it falls back to the processor and is very slow.
"""),
    ("Detail", """
Old video is soft. These two settings make it look crisper. Neither can add detail that the camera never \
recorded.

# Sharpen
Makes edges and fine lines crisper. Only the brightness is sharpened: sharpening the color would bring out color \
noise.
- **using cas** (contrast-adaptive sharpening): sharpens edges more than flat areas, so noise in skies and walls \
stays calm. Usually the better choice.
- **using unsharp:** classic sharpening; even, but with wider bright and dark outlines (halos).
- Too much sharpening shows as halos around edges and gritty noise. **strong** is still clean on most tapes.

# Clarity
Local contrast: makes shapes and outlines stand out from their surroundings, which reads as a punchier, more \
modern picture. It works on a much wider area than sharpen, so the two work well together. Watch bright windows \
and sky for dark outlines at **strong**.
"""),
    ("Motion and size", """
# Interpolate (fps)
Makes new in-between frames, so motion looks smooth like modern video.
- **double:** twice the frame rate, for example 25 to 50 frames per second.
- **50 / 60:** an exact frame rate.
- **off:** no new frames.

The new frames are guessed from the motion. Fast movement, hands, fences and rain can sometimes turn into a short \
smear or wobble. Always look at a busy part with **Preview clip** before a long run. It also takes longer: \
roughly real time for SD video.

# Upscale (x)
Makes the picture 2, 3 or 4 times bigger with Real-ESRGAN, an AI upscaler that runs on the graphics card. It \
draws plausible detail; it cannot bring back real detail that was never recorded, and faces can look artificial.
- **model realesr-animevideov3:** fast (about 15 frames per second at 2x in SD) and clean. Good for tape.
- **model realesrgan-x4plus:** more detail and texture, but about 25 times slower: a 45-minute tape takes days.
- **model realesrgan-x4plus-anime:** for drawn or animated material.

Upscaling needs Real-ESRGAN, a separate free download. Without it, Upscale is greyed out. To add it:
- Download `realesrgan-ncnn-vulkan-20220424-windows.zip` from the Real-ESRGAN releases page on GitHub \
(github.com/xinntao/Real-ESRGAN, release v0.2.5.0).
- Unzip it into `%LOCALAPPDATA%\\vrestore\\tools\\realesrgan`, so that `realesrgan-ncnn-vulkan.exe` and its \
`models` folder are directly in that folder. (Or put it anywhere and set its folder in `config.yaml`: \
`tools: realesrgan: D:\\path\\to\\realesrgan`.)
- Close and open vrestore again.

It needs several GB of free disk space while it runs. A stopped upscale continues where it left off when you \
start it again.
"""),
    ("Film only", """
Only for Super 8 and 8 mm film scans; leave these at **off** for tape.

# Shot at (fps)
Film was shot at 16, 18 or 24 frames per second, but scans are often saved at 25 or 30, so everything moves \
too fast. Pick the speed the film was shot at (Super 8 is usually 18) to make it play at the right speed. The \
result is converted back to a normal video frame rate.

# transfer
- **retime:** the film was scanned frame by frame (every video frame is one film frame).
- **decimate:** the film was filmed off a projector in real time, so some frames appear twice. The doubles are \
removed.

If the film plays too fast, set *Shot at*. If every frame appears twice, use **decimate**.
"""),
    ("Color and tone", """
# Color correction
Turns all color and tone changes on or off. Changing any number below turns it on automatically, unless you have \
set it to **off**.

# The numbers
They start at the preset's values. Only the ones you change are used.
- **Levels (0 to 1):** stretches a dull, grey picture to full contrast, from real black to real white. 1 = full \
stretch. It is averaged over time, so the brightness does not pump.
- **Black point (0 to 0.5):** makes dark greys black. Old tape often has milky, grey blacks. Small values such \
as 0.02 to 0.04 help; too much turns shadows into black blotches.
- **Contrast:** 1 = unchanged, higher = more contrast.
- **Gamma:** 1 = unchanged. Below 1 (for example 0.9) makes the mid-tones richer and slightly darker; above 1 \
brightens them.
- **Saturation:** color strength. 1 = unchanged; 1.1 to 1.2 brings faded colors back; above about 1.3 looks \
garish.
- **Remove cast:** a color tint to take out: **blue** for cold tape, **magenta** for faded film, or red or \
green.
- **Cast strength (0 to 1):** how much of the cast is removed. Check skin and white shirts: too much turns them \
the opposite color.
- **Bottom crop (px):** rows cut off at the bottom of the picture. Tapes have a band of noise there (head \
switching); 8 to 20 rows usually removes it. The tape and film presets also find black borders around the picture and cut them off automatically.

Decimal numbers can be typed with a point or a comma. A number outside its range gives a message before \
anything runs.
"""),
    ("Sound and file", """
# Even loudness
Makes the sound evenly loud (to the -16 LUFS broadcast level). Quiet recordings become audible and loud parts no \
longer blast. The tape and film presets also take out rumble, hiss and background noise.

# No sound
Leaves the sound out of the result.

# Codec
- **h264:** plays everywhere: phones, TVs, browsers. The safe choice.
- **h265:** smaller files at the same quality, but some older devices cannot play them.

# Quality
- **standard:** good quality at a sensible size.
- **best:** higher quality and bigger files; the encoding is slower. Worth it for videos you keep.

The result is an `.mp4` file unless you type another ending in *Save as* (`.mkv`, `.mov`).
"""),
    ("Trying settings", """
Always try settings on a few seconds before restoring a whole tape. Choose a difficult moment: faces, motion, \
dark areas and bright windows.

# Compare frame
Type a time in **At** (`90`, `1:30` or `1:02:30`) and press **Compare frame**. After a few seconds a window shows \
that moment from the original on the left and restored on the right. Change a setting and press it again: the \
same window updates, so you can flip between settings quickly. **Save as…** keeps the picture.

# Preview clip
Renders a few seconds (type how many next to it) from the **At** time, original and restored side by side, and \
opens it in your video player. Use it to check motion: interpolation, stabilization and flicker can only be \
judged moving. Preview clips are saved next to the video as `tape-preview-01-30.mp4`; earlier ones are kept, so \
you can compare them.

# Info
Shows what the video file contains: size, frame rate, length, whether it is interlaced, and the sound.

Compare frame and Preview clip work on one video. To try settings for a folder, pick one of its videos first.
"""),
    ("Restoring and stopping", """
# Show plan
Lists every step that will run, with the picture size and frame rate after each one, and the time an upscale \
will take. Nothing is written.

# Start
Restores the whole video (or every video in the folder). If the result already exists, you are asked before it \
is replaced.

# Stop
Ends the run, together with FFmpeg and Real-ESRGAN. The unfinished file is removed. Finished upscale work and \
measurements are kept: press **Start** again with the same settings and it continues instead of starting over.

# Open result
Plays the finished video, or opens the folder after a folder run.

# Files next to the result
- `tape-restored.restore.log`: a full log of the run, with every FFmpeg command. Look here when something fails.
- `.vrestore-work`: temporary files during the run, deleted when it succeeds.

Closing the window during a run asks first, then stops the run.
"""),
    ("A whole folder", """
Restore every video in a folder with the same settings.

- **1.** Press **Folder…** next to *Browse…* and choose the folder. The number of videos is shown next to \
*Save as*.
- **2.** *Save as* becomes the output folder: a `restored` folder inside it. You can choose another folder, but \
not the folder of the originals.
- **3.** Press **Start**. The status line shows which video is being worked on, for example \
*File 2 of 7: tape2.avi*.

# Details
- Only the videos directly in the folder are used, not those in subfolders, sorted by name.
- vrestore's own files are left out: restored results, preview clips and still pictures.
- **Finished videos are skipped,** so a stopped folder run continues where it left off when you start it again. \
Tick **Redo finished videos** to do them all again.
- **A video that fails does not stop the others.** At the end a table lists every video as done, skipped or \
failed, with the reason.
- Each result gets its own log in the output folder.
"""),
    ("Tips for the best result", """
- **Pick the right preset first.** Most of the improvement comes from the right deinterlacing, crop and color \
for the source.
- **Fix the tone before the detail.** On old tape, the biggest visible gain usually comes from real blacks \
(Levels 1, a small Black point), a little more contrast and saturation, and removing a color cast. Then add \
Clarity and Sharpen.
- **Go easy on denoising.** Light is often enough; strong makes faces look like wax.
- **Check skin.** Faces show every mistake: too much saturation, a cast over-corrected, or a waxy denoise.
- **Check a bright window or sky** for dark outlines from Clarity and Sharpen.
- **Check motion** with Preview clip when Interpolate is on.
- **Know the limits.** A tape holds far less detail than a modern camera, and a low-bitrate digitization loses \
more. No setting can bring that back; upscaling only makes the picture bigger and smoother. If the tapes still \
play, a better capture (for example a Digital8 camcorder over FireWire, or a lossless capture) gains more than \
any filter.
- **Save what works as a preset** with **Save as preset…**, so the next tapes of the same kind are one click.
"""),
    ("Troubleshooting", """
- **"FFmpeg was not found":** the downloadable app has FFmpeg in its `ffmpeg` folder; keep that folder next \
to `vrestore.exe`. Otherwise install FFmpeg (`winget install Gyan.FFmpeg`) and restart the window, or set \
`tools: ffmpeg:` in `config.yaml`.
- **Upscale is greyed out, or "Real-ESRGAN not found" / "model not found":** Real-ESRGAN is not installed, \
or its `models` folder is not next to `realesrgan-ncnn-vulkan.exe`; see *Motion and size*.
- **"Windows protected your PC" when starting the downloaded app:** the app is not signed by a paid \
certificate. Click *More info*, then *Run anyway*.
- **"GPU denoising unavailable":** nlmeans falls back to the processor and is slow. Update the graphics driver, \
or use hqdn3d.
- **Comb-like lines on motion:** set Deinterlace to **on**.
- **The film plays too fast:** set *Shot at (fps)* under *Film only*.
- **Wobbly or smeared shapes:** Interpolate is guessing wrong; set it to **off**.
- **Waxy faces:** lower Denoise.
- **Halos or dark outlines:** lower Sharpen or Clarity.
- **Shadows turn into black blotches:** lower the Black point.
- **Skin looks orange or blue:** change Cast strength, or Remove cast to **none**.
- **Something else failed:** the messages show the error; the full details are in the `.restore.log` next to \
the result.
"""),
    ("Command line", """
Everything in this window can also be done in a terminal, for scripts or many runs. The first line of the \
messages shows the exact command for each run. In PowerShell, from the program folder (in the downloadable app, \
use `.\\restore.exe` from its folder instead of `.\\.venv\\Scripts\\restore.exe`):

- `.\\.venv\\Scripts\\restore.exe tape.avi -o tape.mp4 --preset vhs`
- `.\\.venv\\Scripts\\restore.exe tape.avi --preset vhs --still 1:30` (one compare frame)
- `.\\.venv\\Scripts\\restore.exe tape.avi --preset vhs --preview 1:30` (a preview clip)
- `.\\.venv\\Scripts\\restore.exe "D:\\Tapes" --preset hi8` (a whole folder)
- `.\\.venv\\Scripts\\restore.exe --preset vhs --denoise light --save-preset my-vhs` (save a preset)
- `.\\.venv\\Scripts\\restore.exe --help` (every option)

`--set` changes any setting, even ones not in this window, for example `--set stabilize.smoothing=20`. The \
README file in the program folder describes every option in detail.
"""),
]
