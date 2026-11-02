#!/usr/bin/env python3
"""
xwayland-input-fix: Monitors X11 windows under Xwayland and applies two fixes:

1. Window repositioning: Repositions windows that extend beyond root bounds
   (both x and y axes) to prevent input coordinate clamping.

2. Keyboard activation: Toggles X11 focus briefly when a new app window
   is mapped, working around a Maliit GTK IM module initialization race
   where the onscreen keyboard doesn't appear on first text field focus.

3. Lost-focus restore: Mir's Xwayland WM drops X11 focus to None after
   popups (e.g. Firefox context menu) close, so Firefox never shows the OSK
   again. If Lomiri reports the X11 app as focused, restore its X focus.

On Ubuntu Touch, Xwayland rootless mode sometimes positions windows at
non-zero coordinates. Since X11 clamps pointer/touch coordinates to root
window dimensions, portions of such windows become unreachable.

This daemon uses X11 events (ConfigureNotify/MapNotify) to react instantly,
with a fallback poll every 5 seconds as safety net.

Resource cost: ~17MB RSS, effectively 0% CPU when idle (event-driven).
"""

import ctypes
import ctypes.util
import time
import sys
import os
import signal
import select

# Fallback poll interval (safety net if events are missed)
FALLBACK_POLL_SECONDS = 5

# Delay before focus toggle after new window appears (seconds)
FOCUS_TOGGLE_DELAY = 1.5

# Delay before checking for lost X focus after a window/popup unmaps (seconds)
FOCUS_RESTORE_DELAY = 0.3

# X11 constants
SubstructureNotifyMask = (1 << 19)
ConfigureNotify = 22
MapNotify = 19
UnmapNotify = 18
RevertToPointerRoot = 1
PointerRoot = 1


class XEvent(ctypes.Structure):
    _fields_ = [('type', ctypes.c_int), ('pad', ctypes.c_byte * 188)]


class XConfigureEvent(ctypes.Structure):
    _fields_ = [
        ('type', ctypes.c_int),
        ('serial', ctypes.c_ulong),
        ('send_event', ctypes.c_int),
        ('display', ctypes.c_void_p),
        ('event', ctypes.c_ulong),
        ('window', ctypes.c_ulong),
        ('x', ctypes.c_int),
        ('y', ctypes.c_int),
        ('width', ctypes.c_int),
        ('height', ctypes.c_int),
        ('border_width', ctypes.c_int),
        ('above', ctypes.c_ulong),
        ('override_redirect', ctypes.c_int),
    ]


class XMapEvent(ctypes.Structure):
    _fields_ = [
        ('type', ctypes.c_int),
        ('serial', ctypes.c_ulong),
        ('send_event', ctypes.c_int),
        ('display', ctypes.c_void_p),
        ('event', ctypes.c_ulong),
        ('window', ctypes.c_ulong),
        ('override_redirect', ctypes.c_int),
    ]


class XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ('x', ctypes.c_int), ('y', ctypes.c_int),
        ('width', ctypes.c_int), ('height', ctypes.c_int),
        ('border_width', ctypes.c_int), ('depth', ctypes.c_int),
        ('visual', ctypes.c_void_p), ('root', ctypes.c_ulong),
        ('class_', ctypes.c_int), ('bit_gravity', ctypes.c_int),
        ('win_gravity', ctypes.c_int), ('backing_store', ctypes.c_int),
        ('backing_planes', ctypes.c_ulong), ('backing_pixel', ctypes.c_ulong),
        ('save_under', ctypes.c_int), ('colormap', ctypes.c_ulong),
        ('map_installed', ctypes.c_int), ('map_state', ctypes.c_int),
        ('all_event_masks', ctypes.c_long), ('your_event_mask', ctypes.c_long),
        ('do_not_propagate_mask', ctypes.c_long),
        ('override_redirect', ctypes.c_int), ('screen', ctypes.c_void_p),
    ]


XErrorHandlerFunc = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
# Windows can vanish between XQueryTree and later requests (BadWindow);
# the default Xlib handler would exit the daemon.
_ignore_x_errors = XErrorHandlerFunc(lambda display, event: 0)


def load_x11():
    lib_path = ctypes.util.find_library('X11')
    if not lib_path:
        print("ERROR: libX11 not found", file=sys.stderr)
        sys.exit(1)
    x11 = ctypes.cdll.LoadLibrary(lib_path)
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XQueryTree.restype = ctypes.c_int
    x11.XGetGeometry.restype = ctypes.c_int
    x11.XMoveWindow.restype = ctypes.c_int
    x11.XSync.restype = ctypes.c_int
    x11.XFree.restype = ctypes.c_int
    x11.XCloseDisplay.restype = ctypes.c_int
    x11.XSelectInput.restype = ctypes.c_int
    x11.XPending.restype = ctypes.c_int
    x11.XNextEvent.restype = ctypes.c_int
    x11.XConnectionNumber.restype = ctypes.c_int
    x11.XGetInputFocus.restype = ctypes.c_int
    x11.XSetInputFocus.restype = ctypes.c_int
    x11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                         ctypes.POINTER(XWindowAttributes)]
    x11.XInternAtom.restype = ctypes.c_ulong
    x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x11.XGetWindowProperty.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long,
        ctypes.c_long, ctypes.c_int, ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_void_p)]
    x11.XSetErrorHandler(_ignore_x_errors)
    return x11


def get_root_size(x11, display):
    root = x11.XDefaultRootWindow(display)
    x = ctypes.c_int()
    y = ctypes.c_int()
    w = ctypes.c_uint()
    h = ctypes.c_uint()
    bw = ctypes.c_uint()
    depth = ctypes.c_uint()
    root_ret = ctypes.c_ulong()
    x11.XGetGeometry(display, root, ctypes.byref(root_ret),
                     ctypes.byref(x), ctypes.byref(y),
                     ctypes.byref(w), ctypes.byref(h),
                     ctypes.byref(bw), ctypes.byref(depth))
    return w.value, h.value


def fix_windows(x11, display):
    """Check all top-level windows and reposition any that are out of bounds."""
    root = x11.XDefaultRootWindow(display)
    root_w, root_h = get_root_size(x11, display)

    root_ret = ctypes.c_ulong()
    parent_ret = ctypes.c_ulong()
    children = ctypes.POINTER(ctypes.c_ulong)()
    nchildren = ctypes.c_uint()

    if not x11.XQueryTree(display, root, ctypes.byref(root_ret),
                          ctypes.byref(parent_ret),
                          ctypes.byref(children), ctypes.byref(nchildren)):
        return 0

    fixed = 0
    x_ret = ctypes.c_int()
    y_ret = ctypes.c_int()
    w_ret = ctypes.c_uint()
    h_ret = ctypes.c_uint()
    bw_ret = ctypes.c_uint()
    depth_ret = ctypes.c_uint()
    root_g = ctypes.c_ulong()

    for i in range(nchildren.value):
        wid = children[i]
        if not x11.XGetGeometry(display, wid, ctypes.byref(root_g),
                                ctypes.byref(x_ret), ctypes.byref(y_ret),
                                ctypes.byref(w_ret), ctypes.byref(h_ret),
                                ctypes.byref(bw_ret), ctypes.byref(depth_ret)):
            continue

        wx = x_ret.value
        wy = y_ret.value
        ww = w_ret.value
        wh = h_ret.value

        # Skip tiny windows (helper windows, tooltips, etc.)
        if ww < 100 and wh < 100:
            continue

        # Calculate target position: keep window within root bounds
        new_x = wx
        new_y = wy
        need_move = False

        # Check x-axis: window extends beyond right edge
        if wx > 0 and wx + ww > root_w:
            new_x = max(0, root_w - ww)
            need_move = True

        # Check y-axis: window extends beyond bottom edge
        if wy > 0 and wy + wh > root_h:
            new_y = max(0, root_h - wh)
            need_move = True

        if need_move:
            x11.XMoveWindow(display, wid, new_x, new_y)
            fixed += 1

    if children:
        x11.XFree(children)

    if fixed:
        x11.XSync(display, False)

    return fixed


def focus_toggle(x11, display, target_window):
    """Briefly toggle X11 focus to trigger Maliit IM module reactivation.
    
    Works around a race condition where the onscreen keyboard doesn't
    appear on first text field tap after Firefox starts. The focus cycle
    (blur → refocus) causes GTK's Maliit IM module to re-evaluate its
    activation state, making the keyboard work.
    """
    # Save current focus
    cur_focus = ctypes.c_ulong()
    cur_revert = ctypes.c_int()
    x11.XGetInputFocus(display, ctypes.byref(cur_focus), ctypes.byref(cur_revert))

    # Briefly set focus to PointerRoot (unfocuses the window)
    x11.XSetInputFocus(display, PointerRoot, RevertToPointerRoot, 0)
    x11.XSync(display, False)
    time.sleep(0.05)

    # Restore focus to the target window
    x11.XSetInputFocus(display, target_window, RevertToPointerRoot, 0)
    x11.XSync(display, False)
    print(f"  Focus toggle on 0x{target_window:x}")


_focus_info_bus = None


def lomiri_pid_focused(pid):
    """Ask Lomiri (qtmir com.lomiri.Shell.FocusInfo) whether the app with
    this PID is the focused app. Returns False on any error so we never
    steal focus from a native app."""
    global _focus_info_bus
    try:
        from gi.repository import Gio, GLib
        if _focus_info_bus is None:
            _focus_info_bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = _focus_info_bus.call_sync(
            'com.lomiri.Shell.FocusInfo', '/com/lomiri/Shell/FocusInfo',
            'com.lomiri.Shell.FocusInfo', 'isPidFocused',
            GLib.Variant('(u)', (pid,)), GLib.VariantType('(b)'),
            Gio.DBusCallFlags.NONE, 500, None)
        return bool(res.unpack()[0])
    except Exception as e:
        print(f"  FocusInfo query failed for pid {pid}: {e}")
        _focus_info_bus = None
        return False


def get_wm_pid(x11, display, atom_pid, win):
    actual_type = ctypes.c_ulong()
    actual_format = ctypes.c_int()
    nitems = ctypes.c_ulong()
    bytes_after = ctypes.c_ulong()
    data = ctypes.c_void_p()
    # AnyPropertyType = 0
    ok = x11.XGetWindowProperty(display, win, atom_pid, 0, 1, False, 0,
                                ctypes.byref(actual_type), ctypes.byref(actual_format),
                                ctypes.byref(nitems), ctypes.byref(bytes_after),
                                ctypes.byref(data))
    pid = None
    if ok == 0 and data.value and nitems.value >= 1 and actual_format.value == 32:
        pid = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))[0]
    if data.value:
        x11.XFree(data)
    return pid


def restore_lost_focus(x11, display, atom_pid):
    """Work around Mir's Xwayland WM dropping X11 input focus to None after an
    override-redirect popup (e.g. Firefox long-press context menu) closes.

    With X focus None, Firefox stays deactivated and never calls
    gtk_im_context_focus_in(), so the Maliit OSK never appears again. If X
    focus is None/PointerRoot, no popup is open, and Lomiri says an X11 app's
    PID is the focused app, give that app's toplevel X focus back.
    """
    focus = ctypes.c_ulong()
    revert = ctypes.c_int()
    x11.XGetInputFocus(display, ctypes.byref(focus), ctypes.byref(revert))
    if focus.value not in (0, PointerRoot):
        return False

    root = x11.XDefaultRootWindow(display)
    root_ret = ctypes.c_ulong()
    parent_ret = ctypes.c_ulong()
    children = ctypes.POINTER(ctypes.c_ulong)()
    nchildren = ctypes.c_uint()
    if not x11.XQueryTree(display, root, ctypes.byref(root_ret),
                          ctypes.byref(parent_ret),
                          ctypes.byref(children), ctypes.byref(nchildren)):
        return False
    wins = [children[i] for i in range(nchildren.value)]
    if children:
        x11.XFree(children)

    candidates = []
    attrs = XWindowAttributes()
    for wid in wins:
        if not x11.XGetWindowAttributes(display, wid, ctypes.byref(attrs)):
            continue
        if attrs.map_state != 2:  # IsViewable
            continue
        if attrs.override_redirect:
            # A menu is still open: user is interacting with it, don't touch focus
            if attrs.width >= 50 and attrs.height >= 50:
                return False
            continue
        if attrs.width >= 200 and attrs.height >= 200:
            candidates.append(wid)

    # Topmost first (XQueryTree returns bottom-to-top stacking order)
    for wid in reversed(candidates):
        pid = get_wm_pid(x11, display, atom_pid, wid)
        if pid and lomiri_pid_focused(pid):
            x11.XSetInputFocus(display, wid, RevertToPointerRoot, 0)
            x11.XSync(display, False)
            print(f"  Restored lost X focus to 0x{wid:x} (pid {pid})")
            return True
    return False


def main():
    display_name = os.environ.get('DISPLAY', ':0').encode()

    x11 = load_x11()
    display = x11.XOpenDisplay(display_name)
    if not display:
        print(f"ERROR: Cannot open display {display_name.decode()}", file=sys.stderr)
        sys.exit(1)

    root = x11.XDefaultRootWindow(display)
    root_w, root_h = get_root_size(x11, display)
    print(f"xwayland-input-fix: monitoring {display_name.decode()}, "
          f"root={root_w}x{root_h}")

    atom_pid = x11.XInternAtom(display, b'_NET_WM_PID', False)

    # Subscribe to window configure/map events on root's children
    x11.XSelectInput(display, root, SubstructureNotifyMask)
    x11.XSync(display, False)

    # Get the X connection file descriptor for select()
    x_fd = x11.XConnectionNumber(display)

    # Track known windows (don't toggle focus for windows we've already seen)
    known_windows = set()

    # Pending focus toggles: (deadline_monotonic, window_id)
    pending_toggles = []

    # Deadline for the next lost-focus check (None = not scheduled)
    focus_check_at = None

    # Pre-populate known windows (don't toggle for windows that exist at startup)
    root_ret = ctypes.c_ulong()
    parent_ret = ctypes.c_ulong()
    children = ctypes.POINTER(ctypes.c_ulong)()
    nchildren = ctypes.c_uint()
    if x11.XQueryTree(display, root, ctypes.byref(root_ret),
                      ctypes.byref(parent_ret),
                      ctypes.byref(children), ctypes.byref(nchildren)):
        for i in range(nchildren.value):
            known_windows.add(children[i])
        if children:
            x11.XFree(children)

    # Initial fix pass
    fixed = fix_windows(x11, display)
    if fixed:
        print(f"  Initial fix: {fixed} window(s)")

    # Handle termination gracefully
    running = True

    def on_signal(sig, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    event = XEvent()
    last_poll = time.monotonic()

    while running:
        # Calculate timeout: minimum of fallback poll and next pending toggle
        now = time.monotonic()
        timeout = max(0, FALLBACK_POLL_SECONDS - (now - last_poll))
        if pending_toggles:
            next_toggle = pending_toggles[0][0] - now
            timeout = max(0, min(timeout, next_toggle))
        if focus_check_at is not None:
            timeout = max(0, min(timeout, focus_check_at - now))

        try:
            readable, _, _ = select.select([x_fd], [], [], timeout)
        except (InterruptedError, OSError):
            if not running:
                break
            continue

        need_fix = False

        # Process any pending X events
        while x11.XPending(display) > 0:
            x11.XNextEvent(display, ctypes.byref(event))
            if event.type == ConfigureNotify:
                ce = ctypes.cast(ctypes.pointer(event),
                                 ctypes.POINTER(XConfigureEvent)).contents
                # React to sizeable windows being moved out of bounds (x or y)
                if ce.width >= 100 or ce.height >= 100:
                    x_oob = ce.x > 0 and ce.x + ce.width > root_w
                    y_oob = ce.y > 0 and ce.y + ce.height > root_h
                    if x_oob or y_oob:
                        need_fix = True

            elif event.type == MapNotify:
                me = ctypes.cast(ctypes.pointer(event),
                                 ctypes.POINTER(XMapEvent)).contents
                win = me.window
                # Schedule focus toggle for newly mapped windows we haven't seen
                if win not in known_windows and not me.override_redirect:
                    known_windows.add(win)
                    # Check if window is large enough to be a main app window
                    x_ret = ctypes.c_int()
                    y_ret = ctypes.c_int()
                    w_ret = ctypes.c_uint()
                    h_ret = ctypes.c_uint()
                    bw_ret = ctypes.c_uint()
                    depth_ret = ctypes.c_uint()
                    rg = ctypes.c_ulong()
                    if x11.XGetGeometry(display, win, ctypes.byref(rg),
                                        ctypes.byref(x_ret), ctypes.byref(y_ret),
                                        ctypes.byref(w_ret), ctypes.byref(h_ret),
                                        ctypes.byref(bw_ret), ctypes.byref(depth_ret)):
                        if w_ret.value >= 200 and h_ret.value >= 200:
                            deadline = time.monotonic() + FOCUS_TOGGLE_DELAY
                            pending_toggles.append((deadline, win))
                            print(f"  New window 0x{win:x} ({w_ret.value}x{h_ret.value}), "
                                  f"focus toggle in {FOCUS_TOGGLE_DELAY}s")
                        # Also check bounds for the new window
                        need_fix = True
                elif win not in known_windows:
                    known_windows.add(win)

            elif event.type == UnmapNotify:
                # Popups closing (e.g. Firefox context menu) can leave X focus None
                focus_check_at = time.monotonic() + FOCUS_RESTORE_DELAY

        # Process pending focus toggles that are due
        now = time.monotonic()
        while pending_toggles and pending_toggles[0][0] <= now:
            _, toggle_win = pending_toggles.pop(0)
            try:
                focus_toggle(x11, display, toggle_win)
            except Exception as e:
                print(f"  Focus toggle error: {e}")

        # Fallback: periodic full check
        do_focus_check = False
        if time.monotonic() - last_poll >= FALLBACK_POLL_SECONDS:
            need_fix = True
            do_focus_check = True
            last_poll = time.monotonic()

        if focus_check_at is not None and time.monotonic() >= focus_check_at:
            focus_check_at = None
            do_focus_check = True

        if do_focus_check:
            try:
                restore_lost_focus(x11, display, atom_pid)
            except Exception as e:
                print(f"  Focus restore error: {e}")

        if need_fix:
            fixed = fix_windows(x11, display)
            if fixed:
                print(f"  Fixed {fixed} window(s)")

    x11.XCloseDisplay(display)
    print("xwayland-input-fix: stopped")


if __name__ == '__main__':
    main()
