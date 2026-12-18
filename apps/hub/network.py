"""What the hub laptop knows about its network: the addresses students type, the Wi-Fi name, and whether
Windows Firewall lets other devices in. Used by `hub_serve` and the room sign on the invigilator screen."""
import socket
import subprocess
import sys

FIREWALL_RULE = 'Clarriva Hub (exam Wi-Fi)'      # the name hub_app/windows/firewall-hub.ps1 gives its rule


def _main_address():
    """The address the laptop uses on its real network (Wi-Fi or cable), when it has one. No packet is sent."""
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(('10.255.255.255', 1))
            return probe.getsockname()[0]
        finally:
            probe.close()
    except OSError:
        return None


def addresses():
    """The laptop's own IPv4 addresses that other devices on the Wi-Fi could reach, the real network's first.
    Others (for example Windows' own virtual adapters) follow in case the first does not open."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    main = _main_address()
    usable = lambda a: a and not a.startswith(('127.', '169.254.', '0.'))  # noqa: E731
    rest = sorted(a for a in found if usable(a) and a != main)
    return ([main] if usable(main) else []) + rest


def _run(args):
    if sys.platform != 'win32':
        return None
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=5,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return done


def wifi_name() -> str:
    """The Wi-Fi network the laptop is on, or '' (not on Wi-Fi, or not Windows)."""
    done = _run(['netsh', 'wlan', 'show', 'interfaces'])
    if not done or done.returncode != 0:
        return ''
    for line in done.stdout.splitlines():
        name, _, value = line.partition(':')
        if name.strip() == 'SSID':
            return value.strip()
    return ''


def firewall_allowed():
    """True when the hub's firewall rule is there, False when it is not, None when it cannot be told
    (not Windows)."""
    done = _run(['netsh', 'advfirewall', 'firewall', 'show', 'rule', f'name={FIREWALL_RULE}'])
    if done is None:
        return None
    return done.returncode == 0
