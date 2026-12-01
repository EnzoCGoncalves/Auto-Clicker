"""Meu Auto Clicker - clica sozinho com o mouse ao apertar uma tecla de atalho.

Usa apenas a biblioteca padrão do Python (tkinter + ctypes). Somente Windows.
Para abrir: dois cliques neste arquivo.
"""

import ctypes
import json
import os
import threading
import time
import tkinter as tk
from ctypes import wintypes
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from tkinter import messagebox, ttk

APP_NAME = "Meu Auto Clicker"
CONFIG_FILE = Path(os.environ.get("APPDATA") or Path.home()) / "MeuAutoClicker" / "config.json"

MIN_INTERVAL_MS = 1
# O fantasma põe os cliques numa fila do programa-alvo. Mais rápido que isso a
# fila poderia acumular e continuar clicando depois de parar.
MIN_GHOST_INTERVAL_MS = 10
MAX_INTERVAL_MS = 100 * 3600 * 1000
MAX_REPEAT = 1_000_000
COORD_LIMIT = 32767


# --------------------------------------------------------------------------
# API do Windows
# --------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class INPUT(ctypes.Structure):
    # MOUSEINPUT é o maior membro da união original, então o tamanho confere.
    _fields_ = [("type", wintypes.DWORD), ("mi", MOUSEINPUT)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.GetKeyState.restype = wintypes.SHORT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.argtypes = user32.GetMessageW.argtypes + [wintypes.UINT]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
user32.ChildWindowFromPointEx.restype = wintypes.HWND
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t

INPUT_MOUSE = 0
WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x4000
VK_SHIFT, VK_CONTROL, VK_ALT = 0x10, 0x11, 0x12
VK_LWIN, VK_RWIN = 0x5B, 0x5C
WM_MOUSEMOVE = 0x0200
GA_ROOT = 2
CWP_SKIP_ALL = 0x0007  # ignora janelas invisíveis, desativadas e transparentes
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x20, 0x80, 0x80000, 0x8000000
ERROR_ACCESS_DENIED = 5
SM_SWAPBUTTON = 23
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79

# nome -> (evento de apertar, evento de soltar)
BUTTON_EVENTS = {
    "left": (0x0002, 0x0004),
    "right": (0x0008, 0x0010),
    "middle": (0x0020, 0x0040),
}
# nome -> (mensagem de apertar, de soltar, de apertar no duplo, tecla MK_*)
BUTTON_MESSAGES = {
    "left": (0x0201, 0x0202, 0x0203, 0x0001),
    "right": (0x0204, 0x0205, 0x0206, 0x0002),
    "middle": (0x0207, 0x0208, 0x0209, 0x0010),
}
BUTTON_LABELS = {"left": "Esquerdo", "middle": "Meio", "right": "Direito"}


def cursor_position():
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def window_owner(hwnd):
    """(thread, processo) donos da janela; (0, 0) se ela não existe mais."""
    pid = wintypes.DWORD()
    thread = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return thread, pid.value


def point_is_over_this_app(x, y):
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    return bool(hwnd) and window_owner(hwnd)[1] == os.getpid()


def send_click(button, double):
    """Envia o clique completo de uma vez, para o botão nunca ficar preso."""
    if user32.GetSystemMetrics(SM_SWAPBUTTON):
        button = {"left": "right", "right": "left"}.get(button, button)
    flags = BUTTON_EVENTS[button] * (2 if double else 1)
    inputs = (INPUT * len(flags))()
    for item, flag in zip(inputs, flags):
        item.type = INPUT_MOUSE
        item.mi.dwFlags = flag
    return user32.SendInput(len(flags), inputs, ctypes.sizeof(INPUT)) == len(flags)


class GhostTarget:
    """Um ponto dentro da janela de outro programa, clicado sem usar o mouse.

    O clique vai como mensagem direto para a janela: o cursor não se mexe e o
    foco não muda. Como o ponto é relativo à janela, ele a acompanha se ela for
    movida, e nunca acerta outra janela que passe por cima.
    """

    def __init__(self, root, x, y):
        self.root, self.x, self.y = root, x, y
        self.thread, self.pid = window_owner(root)

    @classmethod
    def from_screen(cls, x, y):
        hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
        root = user32.GetAncestor(hwnd, GA_ROOT) if hwnd else None
        if not root or window_owner(root)[1] == os.getpid():
            return None
        point = wintypes.POINT(x, y)
        user32.ScreenToClient(root, ctypes.byref(point))
        return cls(root, point.x, point.y)

    @property
    def title(self):
        text = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(self.root, text, 256)
        return text.value or "(janela sem título)"

    def exists(self):
        # Confere o dono porque o Windows reaproveita números de janelas fechadas.
        return window_owner(self.root) == (self.thread, self.pid)

    def screen_position(self):
        point = wintypes.POINT(self.x, self.y)
        user32.ClientToScreen(self.root, ctypes.byref(point))
        return point.x, point.y

    def visible(self):
        return bool(user32.IsWindowVisible(self.root)) and not user32.IsIconic(self.root)

    def would_steal_focus(self):
        """Usando outra janela do mesmo programa, o clique puxaria o foco para o alvo."""
        foreground = user32.GetForegroundWindow()
        return (bool(foreground)
                and user32.GetAncestor(foreground, GA_ROOT) != self.root
                and window_owner(foreground)[0] == self.thread)

    def _receiver(self):
        """Janela mais interna no ponto (um botão, a página...) e o ponto dentro dela."""
        hwnd, point = self.root, wintypes.POINT(self.x, self.y)
        while True:
            child = user32.ChildWindowFromPointEx(hwnd, point, CWP_SKIP_ALL)
            if not child or child == hwnd:
                return hwnd, point
            user32.ClientToScreen(hwnd, ctypes.byref(point))
            user32.ScreenToClient(child, ctypes.byref(point))
            hwnd = child

    def click(self, button, double):
        hwnd, point = self._receiver()
        position = (point.y & 0xFFFF) << 16 | (point.x & 0xFFFF)
        down, up, double_down, key = BUTTON_MESSAGES[button]
        messages = [(WM_MOUSEMOVE, 0), (down, key), (up, 0)]
        if double:
            messages += [(double_down, key), (up, 0)]
        ok = True
        for message, keys in messages:
            ok = bool(user32.PostMessageW(hwnd, message, keys, position)) and ok
        return ok


# --------------------------------------------------------------------------
# Tecla de atalho: nomes e validação
# --------------------------------------------------------------------------
# F12 fica de fora porque o Windows a reserva para depuradores.
STANDALONE_KEYS = {0x70 + i: f"F{i + 1}" for i in range(11)}
STANDALONE_KEYS.update({0x60 + i: f"Num {i}" for i in range(10)})
STANDALONE_KEYS.update({
    0x13: "Pause", 0x21: "Page Up", 0x22: "Page Down", 0x23: "End",
    0x24: "Home", 0x2D: "Insert", 0x91: "Scroll Lock",
})
# Letras e números só com Ctrl ou Alt, senão não daria mais para digitá-los.
COMBO_KEYS = {code: chr(code) for code in (*range(0x30, 0x3A), *range(0x41, 0x5B))}


def hotkey_is_valid(mods, vk):
    if mods & ~(MOD_ALT | MOD_CONTROL | MOD_SHIFT):
        return False
    if vk in STANDALONE_KEYS:
        return True
    return vk in COMBO_KEYS and bool(mods & (MOD_ALT | MOD_CONTROL))


def hotkey_name(mods, vk):
    parts = [name for flag, name in
             ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift")) if mods & flag]
    parts.append(STANDALONE_KEYS.get(vk) or COMBO_KEYS.get(vk, "?"))
    return "+".join(parts)


# --------------------------------------------------------------------------
# Configuração
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Config:
    button: str = "left"
    double: bool = False
    interval_ms: int = 100
    repeat: int = 0  # 0 = até parar
    location: str = "cursor"  # "cursor", "fixed" ou "ghost"
    x: int = 0
    y: int = 0
    hotkey_mods: int = 0
    hotkey_vk: int = 0x77  # F8
    topmost: bool = True

    def is_valid(self):
        return (
            self.button in BUTTON_EVENTS
            and self.location in ("cursor", "fixed", "ghost")
            and self.min_interval <= self.interval_ms <= MAX_INTERVAL_MS
            and 0 <= self.repeat <= MAX_REPEAT
            and abs(self.x) <= COORD_LIMIT
            and abs(self.y) <= COORD_LIMIT
            and hotkey_is_valid(self.hotkey_mods, self.hotkey_vk)
        )

    @property
    def min_interval(self):
        return MIN_GHOST_INTERVAL_MS if self.location == "ghost" else MIN_INTERVAL_MS

    @property
    def hotkey_label(self):
        return hotkey_name(self.hotkey_mods, self.hotkey_vk)


def load_config():
    """Lê a configuração salva; qualquer problema volta para o padrão."""
    default = Config()
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if data.get("fixed") is True:  # opções salvas pela primeira versão
            data.setdefault("location", "fixed")
        values = {f.name: data[f.name] for f in fields(Config)
                  if type(data.get(f.name)) is type(getattr(default, f.name))}
        config = replace(default, **values)
    except (OSError, ValueError, AttributeError):
        return default
    return config if config.is_valid() else default


def save_config(config):
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(asdict(config), indent=2), encoding="utf-8")


# --------------------------------------------------------------------------
# Motor de cliques
# --------------------------------------------------------------------------
class Clicker:
    """Clica em uma thread própria, para parar na hora mesmo se a janela travar."""

    def __init__(self, config):
        self.config = config
        self.target = None  # GhostTarget; não é salvo, pois só vale enquanto a janela existe
        self.count = 0
        self.note = ""  # por que está em pausa ou parou sozinho
        self._lock = threading.Lock()
        self._stop = None  # Event da execução atual; None = parado

    @property
    def running(self):
        return self._stop is not None

    def toggle(self):
        with self._lock:
            if self._stop is not None:
                self._stop.set()
                self._stop = None
                self.note = ""
                return
            self.count = 0
            self.note = ""
            if self.config.location == "ghost" and self.target is None:
                self.note = "Escolha o alvo do fantasma em Opções > Clique"
                return
            self._stop = threading.Event()
            threading.Thread(target=self._run, args=(self.config, self.target, self._stop), daemon=True).start()

    def stop(self):
        with self._lock:
            if self._stop is not None:
                self._stop.set()
                self._stop = None

    def _run(self, config, target, stop):
        try:
            self._click_loop(config, target, stop)
        finally:
            with self._lock:
                if self._stop is stop:
                    self._stop = None

    def _click_loop(self, config, target, stop):
        interval = config.interval_ms / 1000
        done = 0
        next_click = time.perf_counter()
        while not stop.is_set():
            if config.location == "ghost":
                clicked, note = self._ghost_click(config, target)
            else:
                clicked, note = self._click_once(config), ""
            done += clicked
            if not stop.is_set():
                self.count, self.note = done, note
            if config.location == "ghost" and not target.exists():
                return
            if config.repeat and done >= config.repeat:
                return
            next_click = max(next_click + interval, time.perf_counter())
            # Dorme em pedaços curtos para o atalho parar sem demora.
            while not stop.is_set():
                remaining = next_click - time.perf_counter()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 0.02))

    @staticmethod
    def _ghost_click(config, target):
        """Devolve (clicou?, aviso)."""
        if not target.exists():
            return False, "Parou: a janela-alvo foi fechada"
        if not target.visible():
            return False, "Em pausa: a janela-alvo está minimizada"
        if target.would_steal_focus():
            return False, "Em pausa: você está em outra janela do mesmo programa"
        # Com Ctrl ou Shift apertado pelo usuário, o alvo veria um Ctrl+clique.
        if any(user32.GetAsyncKeyState(vk) < 0
               for vk in (VK_SHIFT, VK_CONTROL, VK_ALT, VK_LWIN, VK_RWIN)):
            return False, ""
        ctypes.set_last_error(0)
        if target.click(config.button, config.double):
            return True, ""
        if ctypes.get_last_error() == ERROR_ACCESS_DENIED:
            return False, "Em pausa: o alvo exige abrir o auto clicker como administrador"
        return False, "Em pausa: o alvo não está respondendo"

    @staticmethod
    def _click_once(config):
        fixed = config.location == "fixed"
        x, y = (config.x, config.y) if fixed else cursor_position()
        # Nunca clica nas próprias janelas: evita ligar/desligar a si mesmo.
        if point_is_over_this_app(x, y):
            return False
        if fixed and not user32.SetCursorPos(x, y):
            return False
        return send_click(config.button, config.double)


# --------------------------------------------------------------------------
# Tecla de atalho global
# --------------------------------------------------------------------------
class GlobalHotkey:
    """Escuta a tecla em qualquer programa, com o app minimizado ou não."""

    HOTKEY_ID = 1

    def __init__(self, callback):
        self._callback = callback
        self._thread = None
        self._thread_id = 0
        self.active = False

    def start(self, mods, vk):
        self.stop()
        ready = threading.Event()
        self._thread = threading.Thread(target=self._listen, args=(mods, vk, ready), daemon=True)
        self._thread.start()
        ready.wait()
        return self.active

    def stop(self):
        if self._thread is None:
            return
        if self._thread.is_alive():
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(timeout=2)
        self._thread = None
        self.active = False

    def _listen(self, mods, vk, ready):
        message = wintypes.MSG()
        # Cria a fila de mensagens antes de avisar que está pronto.
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        self._thread_id = kernel32.GetCurrentThreadId()
        self.active = bool(user32.RegisterHotKey(None, self.HOTKEY_ID, mods | MOD_NOREPEAT, vk))
        ready.set()
        if not self.active:
            return
        try:
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == WM_HOTKEY:
                    self._callback()
        finally:
            user32.UnregisterHotKey(None, self.HOTKEY_ID)


# --------------------------------------------------------------------------
# Janelas
# --------------------------------------------------------------------------
def center_over(window, parent):
    """Centraliza sobre a janela principal, sem sair da tela."""
    window.update_idletasks()
    w, h = window.winfo_reqwidth(), window.winfo_reqheight()
    x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
    left, top = user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    right = left + user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    bottom = top + user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    x = max(left, min(x, right - w - 20))
    y = max(top, min(y, bottom - h - 80))
    window.geometry(f"+{x}+{y}")


class Dialog(tk.Toplevel):
    def __init__(self, app, title):
        super().__init__(app)
        self.withdraw()
        self.app = app
        self.title(title)
        self.resizable(False, False)
        self.transient(app)
        self.attributes("-topmost", app.config_data.topmost)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.body = ttk.Frame(self, padding="10p")
        self.body.pack(fill="both", expand=True)

    def show(self):
        center_over(self, self.app)
        self.deiconify()
        self.grab_set()
        self.focus_set()

    def close(self):
        self.grab_release()
        self.destroy()


class PositionPicker(tk.Toplevel):
    """Cobre a tela com uma película; o próximo clique define a posição."""

    def __init__(self, parent, on_end):
        super().__init__(parent)
        self._on_end = on_end  # recebe (x, y), ou None se cancelou
        self.overrideredirect(True)
        x, y, w, h = (user32.GetSystemMetrics(m) for m in
                      (SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.attributes("-topmost", True, "-alpha", 0.35)
        self.configure(bg="black", cursor="crosshair")
        tk.Label(self, text="Clique no ponto desejado  (Esc cancela)", bg="black", fg="white",
                 font=("Segoe UI", 24)).place(x=-x + self.winfo_screenwidth() // 2,
                                              y=-y + self.winfo_screenheight() // 4, anchor="n")
        self.bind("<ButtonRelease-1>", lambda _e: self._finish(cursor_position()))
        self.bind("<Escape>", lambda _e: self._finish(None))
        self.update()
        self.grab_set()
        self.focus_force()

    def _finish(self, point):
        # A película some antes do aviso, para dar para ver a janela embaixo dela.
        self.grab_release()
        self.destroy()
        self._on_end(point)


class GhostPointer(tk.Toplevel):
    """Ponteiro desenhado sobre o alvo. É só enfeite: cliques passam por ele."""

    BACKGROUND = "#010203"
    HIDDEN = (-10000, -10000)

    def __init__(self, app):
        super().__init__(app)
        self.title(f"{APP_NAME} - ponteiro")
        self.overrideredirect(True)
        self.configure(bg=self.BACKGROUND)
        self.attributes("-topmost", True, "-transparentcolor", self.BACKGROUND, "-alpha", 0.75)
        tk.Label(self, image=app.icon, bg=self.BACKGROUND, bd=0).pack()
        self._position = None
        # Fica sempre aberto, fora da tela: mostrar e esconder roubaria o foco.
        self.place_at(self.HIDDEN)
        self.update_idletasks()
        hwnd = user32.GetAncestor(self.winfo_id(), GA_ROOT)
        style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
                                 | WS_EX_LAYERED | WS_EX_NOACTIVATE)

    def place_at(self, position):
        if position != self._position:
            self._position = position
            # -4: a ponta do desenho começa 4 pixels para dentro da imagem.
            self.geometry(f"+{position[0] - 4}+{position[1]}")


class ClickDialog(Dialog):
    INTERVAL_PARTS = (("horas", 3_600_000, 99), ("min", 60_000, 59), ("seg", 1000, 59), ("ms", 1, 999))

    def __init__(self, app):
        super().__init__(app, "Opções de clique")
        cfg = app.config_data

        frame = self._section("Botão do mouse")
        self.button = tk.StringVar(value=cfg.button)
        for value, label in BUTTON_LABELS.items():
            self._radio(frame, label, self.button, value)

        frame = self._section("Tipo de clique")
        self.double = tk.BooleanVar(value=cfg.double)
        self._radio(frame, "Simples", self.double, False)
        self._radio(frame, "Duplo", self.double, True)

        frame = self._section("Intervalo entre cliques")
        self.interval = []
        rest = cfg.interval_ms
        for label, factor, maximum in self.INTERVAL_PARTS:
            amount, rest = divmod(rest, factor)
            var = tk.StringVar(value=str(amount))
            ttk.Spinbox(frame, from_=0, to=maximum, width=4, textvariable=var).pack(side="left")
            ttk.Label(frame, text=label).pack(side="left", padx=("2p", "8p"))
            self.interval.append(var)

        frame = self._section("Repetição")
        self.limited = tk.BooleanVar(value=cfg.repeat > 0)
        self.repeat = tk.StringVar(value=str(cfg.repeat or 10))
        self._radio(frame, "Até parar", self.limited, False)
        self._radio(frame, "Repetir", self.limited, True)
        ttk.Spinbox(frame, from_=1, to=MAX_REPEAT, width=8, textvariable=self.repeat,
                    command=lambda: self.limited.set(True)).pack(side="left")
        ttk.Label(frame, text="vezes").pack(side="left", padx="4p")

        frame = self._section("Local do clique")
        self.location = tk.StringVar(value=cfg.location)
        self.x, self.y = tk.StringVar(value=str(cfg.x)), tk.StringVar(value=str(cfg.y))
        self.target = app.clicker.target

        self._radio(self._row(frame), "Onde o mouse estiver", self.location, "cursor")

        row = self._row(frame)
        self._radio(row, "Ponto fixo:", self.location, "fixed")
        for label, var in (("X", self.x), ("Y", self.y)):
            ttk.Label(row, text=label).pack(side="left")
            ttk.Entry(row, width=6, textvariable=var).pack(side="left", padx=("2p", "6p"))
        ttk.Button(row, text="Escolher...", command=lambda: self._pick(self._position_picked)).pack(side="left")

        row = self._row(frame)
        self._radio(row, "Mouse fantasma (deixa o seu mouse livre)", self.location, "ghost")
        ttk.Button(row, text="Escolher alvo...", command=lambda: self._pick(self._target_picked)).pack(side="left")
        self.target_label = ttk.Label(frame, foreground="#555555")
        self.target_label.pack(anchor="w", padx=("14p", 0))
        self._show_target()

        buttons = ttk.Frame(self.body)
        buttons.pack(fill="x", pady=("8p", 0))
        ttk.Button(buttons, text="Cancelar", command=self.close).pack(side="right")
        ttk.Button(buttons, text="OK", command=self._ok, default="active").pack(side="right", padx="6p")
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.close())
        self.show()

    def _section(self, title):
        frame = ttk.LabelFrame(self.body, text=title, padding="6p")
        frame.pack(fill="x", pady="3p")
        return frame

    @staticmethod
    def _row(frame):
        row = ttk.Frame(frame)
        row.pack(fill="x", pady="1p")
        return row

    def _show_target(self):
        if self.target is None or not self.target.exists():
            text = "Alvo: nenhum"
        else:
            title = self.target.title
            text = "Alvo: " + (title if len(title) <= 45 else title[:44] + "…")
        self.target_label.configure(text=text)

    @staticmethod
    def _radio(frame, text, variable, value):
        ttk.Radiobutton(frame, text=text, variable=variable, value=value).pack(side="left", padx=(0, "8p"))

    def _pick(self, on_point):
        self.grab_release()
        self.withdraw()
        self.app.withdraw()
        PositionPicker(self.app, lambda point: self._picker_ended(on_point, point))

    def _picker_ended(self, on_point, point):
        # Antes de reabrir as janelas, para o ponto não cair em cima delas.
        if point is not None:
            on_point(*point)
        self.app.deiconify()
        self.deiconify()
        self.grab_set()
        self.focus_force()

    def _position_picked(self, x, y):
        self.x.set(str(x))
        self.y.set(str(y))
        self.location.set("fixed")

    def _target_picked(self, x, y):
        target = GhostTarget.from_screen(x, y)
        if target is not None:
            self.target = target
            self.location.set("ghost")
        self._show_target()

    def _ok(self):
        try:
            config = self._read()
        except ValueError as error:
            messagebox.showerror(APP_NAME, str(error), parent=self)
            return
        self.app.clicker.target = self.target
        self.app.clicker.note = ""
        self.app.apply_config(config)
        self.close()

    def _read(self):
        interval = sum(self._number(var, label, 0, maximum) * factor
                       for var, (label, factor, maximum) in zip(self.interval, self.INTERVAL_PARTS))
        location = self.location.get()
        minimum = MIN_GHOST_INTERVAL_MS if location == "ghost" else MIN_INTERVAL_MS
        if interval < minimum:
            raise ValueError(f"O intervalo precisa ser de pelo menos {minimum} ms.")
        if location == "ghost" and (self.target is None or not self.target.exists()):
            raise ValueError('Clique em "Escolher alvo..." para dizer onde o fantasma vai clicar.')
        # Campos de opções não escolhidas não impedem o OK.
        repeat = self._number(self.repeat, "Repetir", 1, MAX_REPEAT) if self.limited.get() else 0
        x, y = self.app.config_data.x, self.app.config_data.y
        if location == "fixed":
            x = self._number(self.x, "X", -COORD_LIMIT, COORD_LIMIT)
            y = self._number(self.y, "Y", -COORD_LIMIT, COORD_LIMIT)
        return replace(self.app.config_data, button=self.button.get(), double=self.double.get(),
                       interval_ms=interval, repeat=repeat, location=location, x=x, y=y)

    @staticmethod
    def _number(var, label, minimum, maximum):
        try:
            value = int(var.get().strip() or "0")
        except ValueError:
            raise ValueError(f'"{label}" precisa ser um número inteiro.') from None
        if not minimum <= value <= maximum:
            raise ValueError(f'"{label}" precisa estar entre {minimum} e {maximum}.')
        return value


class HotkeyDialog(Dialog):
    def __init__(self, app):
        super().__init__(app, "Tecla de atalho")
        # Sem isso, apertar a tecla atual aqui ligaria os cliques.
        app.clicker.stop()
        app.hotkey.stop()

        self.mods, self.vk = app.config_data.hotkey_mods, app.config_data.hotkey_vk
        ttk.Label(self.body, text="Aperte a tecla que liga e desliga os cliques:").pack()
        self.key = ttk.Label(self.body, text=app.config_data.hotkey_label, font=("Segoe UI", 18, "bold"))
        self.key.pack(pady="8p")
        self.hint = ttk.Label(self.body, text="F1 a F11, Insert, Home, End, Pause...\n"
                                              "Letras e números: junto com Ctrl ou Alt.", justify="center")
        self.hint.pack()
        buttons = ttk.Frame(self.body)
        buttons.pack(pady=("10p", 0))
        # takefocus=0: Enter e espaço não acionam os botões durante a captura.
        ttk.Button(buttons, text="OK", command=self._ok, takefocus=0).pack(side="left", padx="3p")
        ttk.Button(buttons, text="Cancelar", command=self.close, takefocus=0).pack(side="left", padx="3p")
        self.bind("<KeyPress>", self._pressed)
        self.show()

    def _pressed(self, event):
        mods = 0
        for vk, flag in ((VK_CONTROL, MOD_CONTROL), (VK_ALT, MOD_ALT), (VK_SHIFT, MOD_SHIFT)):
            if user32.GetKeyState(vk) < 0:
                mods |= flag
        if hotkey_is_valid(mods, event.keycode):
            self.mods, self.vk = mods, event.keycode
            self.key.configure(text=hotkey_name(mods, event.keycode))
        return "break"

    def _ok(self):
        self.app.apply_config(replace(self.app.config_data, hotkey_mods=self.mods, hotkey_vk=self.vk))
        self.close()

    def close(self):
        super().close()
        self.app.register_hotkey()


# Ícone próprio: um ponteiro de mouse ('#' contorno, 'o' preenchimento).
ICON = """
#...............
##..............
#o#.............
#oo#............
#ooo#...........
#oooo#..........
#ooooo#.........
#oooooo#........
#ooooooo#.......
#oooooooo#......
#ooooo#####.....
#oo#oo#.........
#o#.#oo#........
##..#oo#........
.....#oo#.......
......##........
"""


def build_icon(master):
    rows = ICON.split()
    image = tk.PhotoImage(master=master, width=32, height=32)
    colors = {"#": "#12324f", "o": "#ffb02e"}
    for row, line in enumerate(rows):
        for col, char in enumerate(line):
            if char in colors:
                image.put(colors[char], to=(col * 2 + 4, row * 2, col * 2 + 6, row * 2 + 2))
    return image


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()
        self.config_data = load_config()
        self.clicker = Clicker(self.config_data)
        self.hotkey = GlobalHotkey(self.clicker.toggle)

        self.title(APP_NAME)
        self.resizable(False, False)
        self.icon = build_icon(self)
        self.iconphoto(True, self.icon)
        self.protocol("WM_DELETE_WINDOW", self.quit_app)
        self._build_menu()
        self._build_body()
        self.apply_topmost()
        self.ghost = GhostPointer(self)

        self.deiconify()
        self._refresh()
        self.after(100, self.register_hotkey)

    def _build_menu(self):
        bar = tk.Menu(self)
        file_menu = tk.Menu(bar, tearoff=False)
        file_menu.add_command(label="Iniciar / Parar", command=self.toggle)
        file_menu.add_separator()
        file_menu.add_command(label="Sair", command=self.quit_app)
        bar.add_cascade(label="Arquivo", menu=file_menu)

        options = tk.Menu(bar, tearoff=False)
        options.add_command(label="Clique...", command=lambda: ClickDialog(self))
        options.add_command(label="Tecla de atalho...", command=lambda: HotkeyDialog(self))
        options.add_separator()
        self.topmost = tk.BooleanVar(value=self.config_data.topmost)
        options.add_checkbutton(label="Sempre visível", variable=self.topmost, command=self._topmost_changed)
        bar.add_cascade(label="Opções", menu=options)

        help_menu = tk.Menu(bar, tearoff=False)
        help_menu.add_command(label="Mostrar / ocultar ajuda", command=self.toggle_help)
        bar.add_cascade(label="Ajuda", menu=help_menu)
        self.configure(menu=bar)

    def _build_body(self):
        body = ttk.Frame(self, padding="12p")
        body.pack(fill="both", expand=True)
        self.main_button = ttk.Button(body, width=44, command=self.toggle)
        self.main_button.pack(fill="x", ipady="4p")
        self.help_button = ttk.Button(body, command=self.toggle_help)
        self.help_button.pack(fill="x", ipady="4p", pady=("10p", "8p"))
        self.status = ttk.Label(body, anchor="center", justify="center", foreground="#555555", wraplength="215p")
        self.status.pack(fill="x")
        self.help_label = ttk.Label(body, justify="left", wraplength="215p")
        self.help_visible = False

    # --- ações -----------------------------------------------------------
    def toggle(self):
        # Sem atalho não haveria como parar com o mouse preso em posição fixa.
        if not self.clicker.running and not self.hotkey.active:
            self._warn_hotkey()
            return
        self.clicker.toggle()

    def toggle_help(self):
        self.help_visible = not self.help_visible
        if self.help_visible:
            self.help_label.pack(fill="x", pady=("8p", 0))
        else:
            self.help_label.pack_forget()

    def apply_config(self, config):
        self.config_data = config
        self.clicker.config = config
        try:
            save_config(config)
        except OSError as error:
            messagebox.showwarning(APP_NAME, f"Não consegui salvar as opções:\n{error}", parent=self)

    def register_hotkey(self):
        if not self.hotkey.start(self.config_data.hotkey_mods, self.config_data.hotkey_vk):
            self._warn_hotkey()

    def _warn_hotkey(self):
        messagebox.showwarning(
            APP_NAME,
            f"A tecla {self.config_data.hotkey_label} já está em uso por outro programa "
            "(ou o auto clicker já está aberto).\n\nEscolha outra em Opções > Tecla de atalho.",
            parent=self)

    def _topmost_changed(self):
        self.apply_config(replace(self.config_data, topmost=self.topmost.get()))
        self.apply_topmost()

    def apply_topmost(self):
        self.attributes("-topmost", self.config_data.topmost)

    def quit_app(self):
        self.clicker.stop()
        self.hotkey.stop()
        self.destroy()

    # --- tela ------------------------------------------------------------
    def _refresh(self):
        cfg, key = self.config_data, self.config_data.hotkey_label
        running = self.clicker.running
        self.main_button.configure(text=f"Pressione {key} para {'parar' if running else 'clicar'}")
        self.help_button.configure(text="Ajuda <<" if self.help_visible else "Ajuda >>")
        target = self.clicker.target
        if self.clicker.note:
            status = self.clicker.note
        elif running:
            status = f"Clicando... {self.clicker.count}"
        else:
            kind = "duplo" if cfg.double else "simples"
            mode = "Fantasma: " if cfg.location == "ghost" else ""
            status = f"{mode}{BUTTON_LABELS[cfg.button]}, {kind}, a cada {self._interval_text(cfg.interval_ms)}"
        show_ghost = (running and cfg.location == "ghost" and target is not None
                      and target.exists() and target.visible())
        self.ghost.place_at(target.screen_position() if show_ghost else GhostPointer.HIDDEN)
        self.status.configure(text=status)
        if self.help_visible:
            self.help_label.configure(text=(
                f"1. Ponha o mouse onde quer clicar.\n"
                f"2. Aperte {key} para começar.\n"
                f"3. Aperte {key} de novo para parar.\n\n"
                "Em Opções > Clique você muda o botão, a velocidade, a quantidade e o local.\n\n"
                "Mouse fantasma: clica sozinho em outra janela e deixa o seu mouse livre. "
                "Em Opções > Clique, use Escolher alvo. Deixe a janela-alvo à vista, e use um "
                "programa diferente dela no outro monitor (ex.: Edge em um, Chrome no outro).\n\n"
                "Por segurança, ele não clica em cima desta janela.\n\n"
                "Se um programa aberto como administrador não receber os cliques, "
                "abra o auto clicker como administrador também."))
        self.after(100, self._refresh)

    @staticmethod
    def _interval_text(ms):
        if ms < 1000:
            return f"{ms} ms"
        parts = []
        for label, factor in (("h", 3_600_000), ("min", 60_000), ("s", 1000), ("ms", 1)):
            amount, ms = divmod(ms, factor)
            if amount:
                parts.append(f"{amount} {label}")
        return " ".join(parts)


def main():
    try:
        # Coordenadas reais da tela e texto nítido em telas com zoom.
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        # Ícone próprio na barra de tarefas, em vez do ícone do Python.
        ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p("MeuAutoClicker"))
    except OSError:
        pass
    App().mainloop()


if __name__ == "__main__":
    main()
