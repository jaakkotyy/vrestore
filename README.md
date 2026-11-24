# vrestore

Restore and enhance digitized home videos: Super 8 film scans, VHS/Hi8 tape
captures and MiniDV.

> Work in progress. Step 1 is done: probe + interlace detection, deinterlace,
> denoise, encode, audio sync, `--dry-run`. The full README with installation
> and usage comes at the end of phase 1.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\restore.exe input.avi -o output.mp4 --preset vhs --denoise medium
```
