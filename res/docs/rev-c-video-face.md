# Video face for the 2.1" round rev C screen

![Preview of the video face (rendered from code with a fake load)](rev-c-video-face.gif)

`video-face-rev-c.py` shows an animated face (flame ring, sparkles, CPU / GPU / RAM rows with a scrolling bar history)
on the 2.1" round (480x480) Turing rev C screen. It is not a theme.

The animated background is a **video stored on the screen and decoded by the screen itself**. The computer only sends
small incremental *video overlay* updates (labels, bars, percentages) every 0.5 s, so the load is very low and the
animation keeps running when the program stops.

The look is based on theme 26. The existing driver and themes are not modified: this adds
`library/lcd/lcd_comm_rev_c_video.py` (an `LcdCommRevC` extension) and `library/video_face/`.

## Requirements
- A 2.1" rev C screen with `REVISION: C` and a 2.1" theme (for example `26`) in `config.yaml`. The program refuses to
  run with another revision or screen size.
- Python dependencies of `requirements.txt`.
- **ffmpeg with libx264 on the PATH**, only to build the loop video once (it is cached in the per-user cache directory,
  `~/.cache/turing-smart-screen-python` on Linux, `~/Library/Caches/...` on macOS, `%LOCALAPPDATA%\turing-smart-screen-python`
  on Windows). Install it with `sudo apt install ffmpeg`, `brew install ffmpeg` or `winget install ffmpeg`.

## Usage
    python video-face-rev-c.py                   # run on the screen
    python video-face-rev-c.py --preview out.gif # composite 3 s with a fake load (.gif or .mp4), no screen needed
    python video-face-rev-c.py --rebuild-video   # rebuild the cached loop video

`config.yaml` is used for `COM_PORT`, `HW_SENSORS`, `BRIGHTNESS`, `DISPLAY_REVERSE` and `RESET_ON_STARTUP` (a soft
reset: stop video/media, the screen is not rebooted). Sensors are read through `library/sensors`, so everything
supported by `HW_SENSORS` works (Nvidia, AMD, LibreHardwareMonitor...). If a value is not available, for example no
supported GPU, a warning is logged once and the row shows `N/A`.

Stop with Ctrl-C (or SIGTERM): the video keeps looping on the screen with the last overlay.

## Configuration
The optional `video_face:` section of `config.yaml` (defaults shown in `config.yaml`, loaded by `library/config.py`):
rows to show and their order, sample period, directory and name prefix of the video on the screen, and the bar colours.
Bars are vertical gradients (like btop): the colour of each pixel row depends on its level, the distance from the
centre line as a percentage of the maximum bar height, not on the bar's value. `BAR_GRADIENT` is a list of
`[level %, [R, G, B]]` stops, sorted by level and covering 0 to 100; colours are linearly interpolated between stops.
The default is light blue up to 25 %, light cyan (35 %), pale cream (42 %, a bright bridge that avoids a muddy
blue-yellow mix), pale yellow (50 %), golden yellow (60 %), amber (70 %), orange (82 %) and red (94-100 %):

```yaml
video_face:
  BAR_GRADIENT:
    - [0,   [25, 160, 230]]   # light blue
    - [25,  [25, 160, 230]]   # light blue until 25 %
    - [35,  [110, 210, 240]]  # light cyan
    - [42,  [235, 245, 205]]  # pale cream (bright bridge, avoids a muddy blue-yellow mix)
    - [50,  [255, 235, 90]]   # pale yellow
    - [60,  [255, 210, 40]]   # golden yellow
    - [70,  [255, 170, 30]]   # amber
    - [82,  [255, 120, 25]]   # orange
    - [94,  [255, 50, 40]]    # red
    - [100, [255, 50, 40]]
```

To change the look, edit, add or remove stops (at least 2, first level 0, last level 100, levels strictly increasing,
RGB 0-255); an invalid list is a configuration error (exit code `2`). A 25 % bar is all blue, an 80 % bar goes from blue
at the centre to amber/orange at its tips, and only bars near 100 % get red tips. The former `BAR_COLOR_*`,
`BLUE_UNTIL`, `YELLOW_FROM`, `YELLOW_UNTIL` and `RED_FROM` keys are ignored (a warning is logged once).

## Errors and exit codes
- The video is checked against the storage limit of the screen **before anything is deleted or written** there; it is
  re-encoded at a higher CRF if needed. An older video of this program is only removed when a new upload is needed.
- Serial errors (write timeout, disconnection, re-enumeration of the port) are logged, then the program backs off, reopens
  or re-detects the port and initialises the video and overlay again. If the screen reports `needReSend` again right
  after re-initialisation, the same backoff applies.
- `0` clean stop; `1` screen not reachable at startup; `2` configuration, unsupported screen/revision, missing ffmpeg or a
  video that cannot fit; `3` the video could not be stored on the screen. Codes 2 and 3 do not fix themselves, so a service
  manager should not restart on them.

## Running as a service (Linux, optional)
A systemd user unit, for example `~/.config/systemd/user/video-face.service` (adjust the paths):

    [Unit]
    Description=Rev C video face
    After=graphical-session.target
    PartOf=graphical-session.target

    [Service]
    WorkingDirectory=%h/turing-smart-screen-python
    ExecStart=%h/turing-smart-screen-python/.venv/bin/python video-face-rev-c.py
    Restart=on-failure
    RestartSec=10
    RestartPreventExitStatus=2 3

    [Install]
    WantedBy=graphical-session.target

Then `systemctl --user daemon-reload && systemctl --user enable --now video-face.service`. Logs are in `log.log` in the
working directory (and in `journalctl --user -u video-face -f`); a status line is logged every 60 s.

## Protocol notes and limitations
Measured on a screen with **ROM 89** (hello reply `chs_5inch.dev1_rom1.89`, which is also what the 2.1" model returns);
other ROM versions or models are untested (a warning is logged for another ROM).
- **Storage**: `/root/video/` holds only about **1.2 MB**. Larger uploads are silently truncated, so the loop is encoded
  at CRF 25 (about 1.0 MB, higher CRF if needed). Upload: `file_rev_done` must be awaited. Do not leave other large
  videos in that directory.
- **Orientation**: the screen plays videos in its native frame. With `DISPLAY_REVERSE: true` the video is pre-rotated with
  `transpose=1` and overlay images with `np.rot90(upright, 3)`; both were confirmed upright by eye. For
  `DISPLAY_REVERSE: false` an extra 180 degrees is added (`transpose=2`, `np.rot90(upright, 1)`): this is **derived, not
  verified** on a device.
- **Update framing**: the display reads 249 data bytes from each 250-byte packet (the 250th is a separator) and the
  `EF 69` terminator is part of that stream, so it must be chunked together with the payload. The old
  `LcdCommRevC._generate_update_image` chunked only the payload; updates whose raw length n satisfies n = 248 or 0
  (mod 249) (248, 249, 497, 498, ...) lost the terminator, plus n = 250 under the old `> 250` threshold. The status
  then showed a sticky `needReSend:1`. The fix is in `_generate_update_image` (upstream PR #1149).
- **Count**: the update count must restart at 0 after every full frame or full overlay init and rise by exactly 1.
  `needReSend:1` is only cleared by a full frame or overlay init, which is what the program does on any bad status.
- **Status**: `QUERY_STATUS` returns `needReSend:N|renderCnt:M`. `renderCnt` rises about 30 per second while the video
  plays; if it stalls the video is started again (and re-uploaded if it is gone).
- Overlay pixel format is 3 bytes per pixel (`B&0xFC | a4>>2`, `G&0xFC | a4&3`, `R`, `a4 = alpha>>4`); the colour
  fidelity compared to other encodings was not checked by eye. Typical update: 10 ms for the rows (about 2-5 KB).

## Credits
The overlay protocol derives from PR #348 of mathoudebine/turing-smart-screen-python by gwendal-h (incremental overlay
updates) and from maylton/turing-smart-screen-video-overlay (video overlay initialisation and visibility map), both
GPL-3.0 like this project.
