"""نافذة البرنامج على محرك Edge (WebView2): ترسم بكرت الشاشة، ونفس واجهة الجوال.

النافذة برنامج صغير لحاله، ويكلم البرنامج الأساسي عن طريق أنبوب بينهم (سطور JSON).
البرنامج الأساسي هو اللي عنده الدخول والتنبيهات والأيقونة، والنافذة تطلب منه.
لو المحرك مو موجود، يرجع البرنامج لنافذته القديمة.
"""
import json
import os
import queue
import subprocess
import sys
import threading

SITE = "https://abwoowd6-dotcom.github.io/tathkerati/?desk=1"
HERE = os.path.dirname(os.path.abspath(__file__))
WAIT = 25  # ثواني لأي طلب
TITLE = "تذكيراتي "  # المسافة تفرقها عن النافذة القديمة المخفية


class Window:
    """جهة البرنامج الأساسي."""

    def __init__(self, answers, on_ready, on_lost, url=SITE):
        self.answers = answers      # اسم الطلب -> دالة ترد عليه
        self.on_ready, self.on_lost = on_ready, on_lost
        self.state = {}             # وش قدام المستخدم الحين: focus و chat
        self.ready = False
        self.lock = threading.Lock()
        self.proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), url, str(os.getpid())], cwd=HERE,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self.listen, daemon=True).start()

    def send(self, **msg):
        try:
            with self.lock:
                self.proc.stdin.write((json.dumps(msg) + "\n").encode())
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass  # النافذة انقفلت، و listen يتصرف

    def listen(self):
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("fn") == "ready":
                self.ready = True
                try:
                    self.on_ready()
                except RuntimeError:
                    pass  # البرنامج يقفل
            elif msg.get("fn") == "state":
                self.state = msg["args"][0]
            else:
                threading.Thread(target=self.answer, args=(msg,), daemon=True).start()
        self.ready, self.state = False, {}
        try:
            self.on_lost()
        except RuntimeError:
            pass

    def answer(self, msg):
        out = {"reply": msg.get("id")}
        try:
            out["value"] = self.answers[msg["fn"]](*msg.get("args", []))
        except Exception as err:  # noqa: BLE001  الخطأ يوصل للواجهة وهي تعرضه
            out["error"] = str(err) or type(err).__name__
        self.send(**out)

    def show(self, where=None):
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(self.proc.pid)  # عشان تطلع قدام
        self.send(cmd="show", where=where)

    def close(self):
        self.send(cmd="quit")
        try:
            self.proc.wait(3)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# ---------- جهة النافذة ----------
def main(url):
    out = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    sys.stdout = sys.stderr = open(os.devnull, "w")  # أي طباعة ثانية ما تخرّب الأنبوب
    import ctypes
    import webview

    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("abwoo.reminders")
    place_file = os.path.join(HERE, "window.json")
    lock, waiting, count = threading.Lock(), {}, [0]

    def tell(fn, *args, id_=None):
        with lock:
            out.write((json.dumps({"fn": fn, "args": args, "id": id_}) + "\n").encode())

    def ask(fn, *args):
        with lock:
            count[0] += 1
            n = count[0]
        waiting[n] = box = [threading.Event(), None]
        tell(fn, *args, id_=n)
        box[0].wait(WAIT)
        waiting.pop(n, None)
        return box[1] or {"error": "timeout"}

    class Api:
        def ask(self, fn, args):
            return ask(fn, *(args or []))

        def state(self, now):
            tell("state", now)

        def hide(self):
            hide()

    def place():
        """آخر مكان ومقاس، لو لسا على شاشة موجودة."""
        try:
            with open(place_file, encoding="utf-8") as f:
                p = json.load(f)
            if any(s.x <= p["x"] + 100 < s.x + s.width and s.y <= p["y"] + 20 < s.y + s.height for s in webview.screens):
                return {k: p[k] for k in ("x", "y", "width", "height")}
        except (OSError, ValueError, KeyError):
            pass
        # أول مرة: نص الشاشة الأساسية، وكاملة داخلها
        s = next((s for s in webview.screens if s.x == 0 and s.y == 0), webview.screens[0])
        height = min(920, s.height - 90)
        return {"x": s.x + (s.width - 560) // 2, "y": s.y + max(10, (s.height - 50 - height) // 2), "width": 560, "height": height}

    w = webview.create_window(TITLE, url, js_api=Api(), hidden=True, min_size=(400, 520),
                              background_color="#0f3937", text_select=True, **place())
    quitting = []
    # أوامر النافذة في خيط لحاله: لو تأخر واحد منها، الردود على الصفحة ما توقف
    todo = queue.Queue()

    def hide():
        tell("state", {})  # من أول لحظة، عشان رسالة توصل وهي تختفي يطلع لها إشعار
        todo.put(lambda: js("window.deskHidden && deskHidden()"))
        save()
        w.hide()
        tell("state", {})

    def save():
        if w.x < -30000:  # مصغّرة
            return
        try:
            with open(place_file, "w", encoding="utf-8") as f:
                json.dump({"x": w.x, "y": w.y, "width": w.width, "height": w.height}, f)
        except OSError:
            pass

    def closing():
        if quitting:
            return True
        threading.Thread(target=hide, daemon=True).start()  # زر الإغلاق يخفيها بس، والتنبيهات تظل
        return False

    def hands():
        w.events.loaded.wait()  # أي أمر قبل ما تجهز الصفحة ممكن يعلقها
        while True:
            job = todo.get()
            try:
                job()
            except Exception:  # noqa: BLE001
                pass

    def js(code):
        w.run_js(code)

    def bring(where):
        w.show()
        w.restore()
        # من الويندوز مباشرة: on_top في المكتبة ينادي النافذة من خيط ثاني ويجمّدها
        user = ctypes.WinDLL("user32")
        user.FindWindowW.restype = ctypes.c_void_p
        user.SetForegroundWindow(ctypes.c_void_p(user.FindWindowW(None, TITLE)))
        js(f"window.deskShown && deskShown({json.dumps(where)})")

    def orders():
        for line in sys.stdin.buffer:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "reply" in msg:
                box = waiting.get(msg["reply"])
                if box:
                    box[1] = {k: msg.get(k) for k in ("value", "error")}
                    box[0].set()
            elif msg.get("cmd") == "show":
                todo.put(lambda where=msg.get("where"): bring(where))
            elif msg.get("cmd") == "changed":
                todo.put(lambda: js("window.deskChanged && deskChanged()"))
            elif msg.get("cmd") == "quit":
                break
        leave()

    def leave():
        quitting.append(1)
        threading.Timer(2, os._exit, (0,)).start()  # مهما صار ما تظل النافذة لحالها
        save()
        w.destroy()

    def watch_parent():
        """لو البرنامج الأساسي طلع فجأة، نطلع وراه."""
        k = ctypes.WinDLL("kernel32")
        k.OpenProcess.restype = ctypes.c_void_p
        handle = k.OpenProcess(0x00100000, False, int(sys.argv[2]))  # SYNCHRONIZE
        if handle:
            k.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF)
            leave()

    def started():
        threading.Thread(target=hands, daemon=True).start()
        threading.Thread(target=orders, daemon=True).start()
        threading.Thread(target=watch_parent, daemon=True).start()
        if w.events.loaded.wait(40):
            tell("ready")

    w.events.closing += closing
    icon = os.path.join(HERE, "icon.ico")
    webview.start(started, private_mode=False, storage_path=os.path.join(HERE, "window-data"),
                  icon=icon if os.path.exists(icon) else None)


if __name__ == "__main__":
    main(sys.argv[1])
