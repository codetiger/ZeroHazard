# Gowin EDA

**Used: the native macOS build** (Gowin Education v1.9.11.03 for macOS, installed as
`/Applications/GowinIDE.app`, arm64). `flow/zh_gowin.py` calls its `gw_sh` directly. The bundled
`gw_sh` has a Linux-style `$ORIGIN` rpath, so it needs `DYLD_LIBRARY_PATH`/`DYLD_FRAMEWORK_PATH` set to
`.../Gowin_EDA/IDE/lib`, as the app's own launcher does; the script handles this. A full-config build takes
about 1.5 minutes.

The Docker route below (Linux build under x86-64 emulation) is a fallback, used with `zh_gowin.py --docker`.

## Docker fallback

The vendor flow is only used to compare against the open flow (Phase 0 exit check 2) and to build board
bitstreams with hold-time analysis.

1. Sign in at https://www.gowinsemi.com/en/support/download_eda/ (free account) and download
   **Gowin V1.9.11.03 Education, Linux x64** (`Gowin_V1.9.11.03_Education_Linux.tar.gz`). The public
   CDN URL used by the Arch package (`cdn.gowinsemi.com.cn/...`) returned 404 on 2026-12-16.
   Expected SHA-256 (from the Arch package): `6fd392f7473b24d847b6f8ebdc7a185c591826ba35d8d0e517961030d446f9f7`.
2. Put it in `tools/gowin/dl/`.
3. `docker build --platform linux/amd64 -t zh-gowin:1.9.11.03 tools/gowin`
4. `python3 flow/zh_gowin.py CONFIG --mhz F` (see the script header).

The Education edition is free and has no license file. If it turns out not to support GW2AR-18C, the Standard
edition needs a (free) license from Gowin.
