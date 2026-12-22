"""Clarriva Hub as a Windows app: one window around the hub's own pages, a tray icon, no console.

Run by `Clarriva Hub.exe` (or `pythonw.exe -m hub_desktop.app`). Everything that can be decided without a window
lives in startup.py / closing.py / pages.py and is tested; this file only joins them to Windows.
"""
import ctypes
import os
import sys
import threading
import time

from hub_desktop import closing, pages, startup

TITLE = 'Clarriva Hub'
MUTEX = 'Local\\ClarrivaHubApp'
AUMID = 'Clarriva.Hub'
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def _here():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))      # the app folder (backend\)


def _icon():
    for p in (os.path.join(_here(), 'hub_desktop', 'assets', 'clarriva.ico'),):
        if os.path.exists(p):
            return p
    return None


def bring_first_window_to_front():
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, TITLE)
    if hwnd:
        user32.ShowWindow(hwnd, 5)          # SW_SHOW (also works on a hidden window)
        user32.ShowWindow(hwnd, 9)          # SW_RESTORE (if minimised)
        user32.SetForegroundWindow(hwnd)


def keep_awake(on):
    """While an exam is running ask Windows not to sleep (no permission needed). Off again afterwards."""
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


class Tray:
    """A notification-area icon through the .NET bridge pywebview already loads. Created on the window's own thread."""

    def __init__(self, form, icon_path, on_open, on_stop):
        import clr  # noqa: F401
        from System import Action
        self.form, self.icon_path, self.on_open, self.on_stop = form, icon_path, on_open, on_stop
        self.ni = None
        form.Invoke(Action(self._create))

    def _create(self):
        import clr
        clr.AddReference('System.Windows.Forms'); clr.AddReference('System.Drawing')
        from System import EventHandler
        from System.Drawing import Icon, SystemIcons
        from System.Windows.Forms import ContextMenuStrip, NotifyIcon
        ni = NotifyIcon()
        ni.Icon = Icon(self.icon_path) if self.icon_path else SystemIcons.Application
        ni.Text = TITLE
        menu = ContextMenuStrip()
        menu.Items.Add('Open Clarriva Hub').Click += EventHandler(lambda s, e: self.on_open())
        menu.Items.Add('Stop Clarriva Hub').Click += EventHandler(lambda s, e: self.on_stop())
        ni.ContextMenuStrip = menu
        ni.DoubleClick += EventHandler(lambda s, e: self.on_open())
        ni.Click += EventHandler(lambda s, e: self.on_open() if self._left_click() else None)
        ni.Visible = True
        self.ni = ni

    @staticmethod
    def _left_click():
        from System.Windows.Forms import Control, MouseButtons
        return Control.MouseButtons == MouseButtons.Left

    def tell(self, text):
        from System import Action
        from System.Windows.Forms import ToolTipIcon
        if self.ni:
            self.form.Invoke(Action(lambda: self.ni.ShowBalloonTip(8000, TITLE, text, ToolTipIcon.Info)))

    def remove(self):
        from System import Action
        if self.ni:
            def gone():
                self.ni.Visible = False
                self.ni.Dispose()
            try:
                self.form.Invoke(Action(gone))
            except Exception:       # noqa: BLE001 - the window may already be gone
                pass


def message_box(text):
    ctypes.windll.user32.MessageBoxW(0, text, TITLE, 0x40)        # MB_ICONINFORMATION


def main():
    data = startup.data_dir()
    startup.ensure_dirs(data)
    log = os.path.join(data, 'logs', 'hub.log')
    startup.redirect_output(log)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(AUMID)

    instance = startup.SingleInstance(MUTEX)
    if not instance.acquire():
        bring_first_window_to_front()
        return 0

    import webview
    app = _here()
    port = int(os.environ.get('HUB_PORT', '8000'))
    os.environ.update(startup.build_environment(data, app, dict(os.environ), port))
    if app not in sys.path:
        sys.path.insert(0, app)

    problem = startup.preflight(os.environ['HUB_WEB_DIR'], port)
    if problem:
        print('Cannot start:', problem.code)
        webview.create_window(TITLE, html=pages.error_html(problem), width=620, height=420)
        webview.start(icon=_icon(), gui='edgechromium', private_mode=True)
        return 1

    server = startup.ServerThread(lambda: startup.run_hub_server(port))
    server.start()
    state = {'up': False, 'tray': None, 'stopping': False}
    prefs = closing.load_prefs(data)
    window = webview.create_window(TITLE, html=pages.loading_html(), width=1180, height=760, min_size=(900, 600))

    def leave():
        state['stopping'] = True
        keep_awake(False)
        if state['tray']:
            state['tray'].remove()
        pid_file = os.environ.get('HUB_PID_FILE')
        if pid_file and os.path.exists(pid_file):
            os.remove(pid_file)
        instance.release()
        os._exit(0)                                         # the server threads end with the process

    def on_closing():
        if state['stopping'] or not state['up']:
            return True                                     # still starting, or being stopped on purpose
        action = closing.on_close(closing.exam_is_running(), prefs['told_about_tray'])
        if action == 'quit':
            threading.Thread(target=leave, daemon=True).start()
            return True
        window.hide()
        if action == 'hide_and_tell':
            prefs['told_about_tray'] = True
            closing.save_prefs(data, prefs)
            if state['tray']:
                state['tray'].tell(closing.TELL_ONCE)
        return False                                        # cancel the close: the hub keeps running

    def on_stop():
        decision = closing.on_stop(closing.exam_is_running())
        if decision.action == 'refuse':
            message_box(decision.message)
            return
        leave()

    def watch_awake():
        while not state['stopping']:
            keep_awake(closing.exam_is_running() is not False)
            time.sleep(30)

    def run(win):
        if not startup.wait_until_up(port, timeout=120, server=server):
            print('The hub did not start:', repr(server.error))
            win.load_html(pages.crash_html(os.path.dirname(log)))
            return
        state['up'] = True
        win.load_url(f'http://127.0.0.1:{port}/invigilator/')
        state['tray'] = Tray(win.native, _icon(), win.show, on_stop)
        threading.Thread(target=watch_awake, daemon=True).start()

    window.events.closing += on_closing
    webview.start(run, window, icon=_icon(), gui='edgechromium', private_mode=True)
    if not state['stopping']:
        leave()
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()         # goes to hub.log (output was redirected first)
        raise
