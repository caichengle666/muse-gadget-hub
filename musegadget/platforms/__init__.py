"""Platform-specific code, one folder per platform.

``windows/``  Win32, UI Automation, DXGI: the Windows desktop.
``linux/``    X11 and AT-SPI: the Linux desktop (the daemon runs as root and borrows
              the user's display, see ``linux/xsession.py``).
``android/``  The phone app's Python side; the Kotlin app calls
              ``musegadget.platforms.android.droidapp`` through Chaquopy.

Shared code lives in ``musegadget/`` itself. Some shared modules (screen, raw_input,
sequence, triggers, apps, pixels, ...) define a command once for every platform and
carry the Windows implementation inside, picking another platform's module at run
time. Every module here imports on every platform: OS libraries are loaded only
when a function needs them, so the executor can import them all and choose.
Modules of one platform never import another platform's folder.
"""
