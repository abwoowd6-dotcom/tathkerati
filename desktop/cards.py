"""قائمة البرنامج: كل صف Canvas واحد نرسم عليه، بدل عشرات القطع، فيفتح بسرعة وما يعلق."""
import ctypes
import struct
import time
import tkinter as tk
import tkinter.font as tkfont
import zlib

import customtkinter as ctk

_fonts = {}


def scale_of(widget):
    return ctk.ScalingTracker.get_widget_scaling(widget)


def font_of(ui, size, bold, over, k):
    key = (round(size * k), bold, over)
    if key not in _fonts:
        _fonts[key] = tkfont.Font(family=ui.FONT, size=-key[0], weight="bold" if bold else "normal", overstrike=over)
    return _fonts[key]


class Card(ctk.CTkCanvas):
    """لوحة صف واحد. المقاسات بنقاط البرنامج، وتتكبر لحالها مع تكبير الشاشة."""

    def __init__(self, app, ui, wrap, width=None, master=None):
        self.app, self.ui, self.wrap = app, ui, wrap
        self.k = scale_of(app.root)
        self.width = width or app.rows.width() / self.k
        self.n = 0
        self.row = master is None  # صف في القائمة، أو شريط أزرار لحاله
        super().__init__(master or app.list, bg=ui.BG, highlightthickness=0, width=round(self.width * self.k), height=1)

    def px(self, v):
        return round(v * self.k)

    def font(self, size, bold=False, over=False):
        return font_of(self.ui, size, bold, over, self.k)

    def lines(self, text, size, bold=False, width=None, over=False):
        """النص مقسوم أسطر على العرض."""
        return self.wrap(text, self.font(size, bold, over), self.px(width) if width else None)

    def height(self, text, size, bold=False):
        return (text.count("\n") + 1) * self.font(size, bold).metrics("linespace") / self.k

    def measure(self, text, size, bold=False):
        f = self.font(size, bold)
        return max(f.measure(x) for x in text.split("\n")) / self.k

    def text(self, x, y, text, size, color, bold=False, anchor="ne", over=False, justify="right"):
        return self.create_text(self.px(x), self.px(y), text=text, font=self.font(size, bold, over), fill=color,
                                anchor=anchor, justify=justify)

    def box(self, x0, y0, x1, y1, r, fill, border=None, bw=0, tag="box"):
        """مستطيل بزوايا ناعمة."""
        if border and bw:
            self.box(x0, y0, x1, y1, r, border, tag=tag)
            x0, y0, x1, y1, r = x0 + bw, y0 + bw, x1 - bw, y1 - bw, r - bw
        a, b, c, d = self.px(x0), self.px(y0), self.px(x1), self.px(y1)
        q = max(1, min(self.px(r), (c - a) // 2, (d - b) // 2))
        for cx, cy in {(a + q, b + q), (c - q, b + q), (a + q, d - q), (c - q, d - q)}:
            if self.ui.IS_MAC:  # الماك ينعّم الدواير لحاله، والخط اللي نرسم فيه الزوايا موجود في الويندوز بس
                self.create_oval(cx - q, cy - q, cx + q, cy + q, fill=fill, width=0, tags=tag)
            else:
                self.create_aa_circle(cx, cy, q, fill=fill, tags=tag)
        if c - a > 2 * q:
            self.create_rectangle(a + q, b, c - q, d, fill=fill, width=0, tags=tag)
        if d - b > 2 * q:
            self.create_rectangle(a, b + q, c, d - q, fill=fill, width=0, tags=tag)

    def back(self, x0, y0, x1, y1, r, fill, border=None, bw=0):
        """خلفية الكرت، ورا كل اللي انرسم."""
        self.box(x0, y0, x1, y1, r, fill, border, bw, tag="back")
        first = [i for i in self.find_all() if "back" not in self.gettags(i)]
        if first:
            self.tag_lower("back", first[0])

    def click(self, tag, cmd, normal=None, hover=None):
        def paint(color):
            if color:
                self.itemconfigure(tag + "-box", fill=color)

        def go(e):
            if self.winfo_exists():
                cmd()
        self.tag_bind(tag, "<Enter>", lambda e: (self.configure(cursor="hand2"), paint(hover)))
        self.tag_bind(tag, "<Leave>", lambda e: (self.configure(cursor=""), paint(normal)))
        # بعد ما يخلص الماوس من الحدث، لأن الأمر ممكن يمسح الصف نفسه
        self.tag_bind(tag, "<ButtonRelease-1>", lambda e: self.after(1, go, e))

    def button(self, x, y, label, cmd, color, size=13, bold=False, fill=None, w=30, h=30, side="left", back=None,
               line=None):
        """زر مدوّر. x طرفه من جهة side، ويرجّع مكان الطرف الثاني."""
        u = self.ui
        self.n += 1
        tag = f"b{self.n}"
        w = max(w, self.measure(label, size, bold) + 16)
        x0 = x if side == "left" else x - w
        normal = fill or back or u.CARD
        if line:  # زر بحدود بس
            self.box(x0, y, x0 + w, y + h, h / 2, line, tag=tag)
        b = 1 if line else 0
        self.box(x0 + b, y + b, x0 + w - b, y + h - b, h / 2 - b, normal, tag=tag + "-box")
        i = self.text(x0 + w / 2, y + h / 2, label, size, color, bold, anchor="center")
        for item in (*self.find_withtag(tag + "-box"), i):
            self.addtag_withtag(tag, item)
        self.click(tag, cmd, normal, u.FIELD_HOVER if fill else u.FIELD)
        return x0 + w if side == "left" else x0

    def tick(self, x, y, on, cmd):
        """دائرة الصح."""
        u = self.ui
        self.box(x - 15, y - 15, x + 15, y + 15, 15, u.GREEN if on else u.MUTED, tag="tick")
        if not on:
            self.box(x - 13, y - 13, x + 13, y + 13, 13, u.CARD, tag="tick-box")
            for item in self.find_withtag("tick-box"):
                self.addtag_withtag("tick", item)
        else:
            self.addtag_withtag("tick", self.text(x, y, "✓", 14, "#06130d", True, anchor="center"))
        self.click("tick", cmd, None if on else u.CARD, None if on else u.FIELD)

    def done(self, height):
        self.configure(height=self.px(height))
        if self.row:
            self.app.rows.made = self


class Curtain:
    """تبديل الصفحة: صورة من الصفحة القديمة تغطي النافذة لين تجهز الجديدة كاملة وراها، وبعدها تنشال مرة وحدة.

    الويندوز يرسم كل زر وخانة لحالها، فبدون هذا تشوف الصفحة تنبني قطعة قطعة. الماك يجمعها لحاله.
    """

    LONGEST = 1.5  # ثواني، وبعدها نشيل الغطا مهما صار

    def __init__(self, app, mac):
        self.app, self.root = app, app.root
        self.win, self.since, self.calm, self.last = None, 0.0, 0, None
        self.api = None if mac else WinApi()

    def close(self):
        r = self.root
        if self.api is None or self.win or r.state() != "normal" or not r.winfo_viewable():
            return
        w, h = r.winfo_width(), r.winfo_height()
        self.bmp = self.api.photo(r.winfo_id(), w, h)
        self.win = self.api.cover(r.winfo_id(), self.bmp, r.winfo_rootx(), r.winfo_rooty(), w, h)
        self.since, self.calm, self.last = time.monotonic(), 0, None
        r.after(20, self.look)

    def look(self):
        """جاهزة؟ ما فيه صفوف باقية ولا تمرير، وشكلها ما تغيّر ثلاث مرات ورا بعض."""
        r, a = self.root, self.app
        r.update_idletasks()
        w, h = r.winfo_width(), r.winfo_height()
        bmp = self.api.photo(r.winfo_id(), w, h)
        now = self.api.mark(bmp, w, h)
        self.api.gdi.DeleteObject(bmp)
        busy = (a.rows.job or a.rows.bar_job or a.team_view.scroll_job or now != self.last
                or self.api.user.GetQueueStatus(0x0020) >> 16)  # QS_PAINT: باقي أزرار ما جا دورها ترسم
        self.calm, self.last = 0 if busy else self.calm + 1, now
        if self.calm < 3 and time.monotonic() - self.since < self.LONGEST:
            r.after(20, self.look)
        else:
            self.open()

    def open(self):
        self.api.user.DestroyWindow(self.win)
        self.api.gdi.DeleteObject(self.bmp)
        self.win = None


class WinApi:
    """أوامر الويندوز اللي يحتاجها الغطا. نسخة خاصة من المكتبات، عشان ما نغيّر تعريفات غيرنا."""

    def __init__(self):
        P, I = ctypes.c_void_p, ctypes.c_int
        self.user, self.gdi = u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        self.dwm = ctypes.WinDLL("dwmapi")
        for f, res, args in (
                (u.GetDC, P, [P]), (u.ReleaseDC, I, [P, P]), (u.GetAncestor, P, [P, ctypes.c_uint]), (u.DestroyWindow, I, [P]),
                (u.CreateWindowExW, P, [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, I, I, I, I, P, P, P, P]),
                (u.SendMessageW, P, [P, ctypes.c_uint, P, P]), (u.SetWindowPos, I, [P, P, I, I, I, I, ctypes.c_uint]),
                (u.UpdateWindow, I, [P]), (g.CreateCompatibleDC, P, [P]), (g.CreateCompatibleBitmap, P, [P, I, I]),
                (g.SelectObject, P, [P, P]), (g.DeleteObject, I, [P]), (g.DeleteDC, I, [P]),
                (g.BitBlt, I, [P, I, I, I, I, P, I, I, ctypes.c_uint]),
                (g.GetDIBits, I, [P, P, ctypes.c_uint, ctypes.c_uint, P, P, ctypes.c_uint])):
            f.restype, f.argtypes = res, args

    def photo(self, hwnd, w, h):
        """صورة اللي مرسوم في النافذة الحين، حتى لو فوقها شي."""
        u, g = self.user, self.gdi
        dc = u.GetDC(hwnd)
        mem, bmp = g.CreateCompatibleDC(dc), g.CreateCompatibleBitmap(dc, w, h)
        old = g.SelectObject(mem, bmp)
        g.BitBlt(mem, 0, 0, w, h, dc, 0, 0, 0x00CC0020)
        g.SelectObject(mem, old)
        g.DeleteDC(mem)
        u.ReleaseDC(hwnd, dc)
        return bmp

    def mark(self, bmp, w, h):
        """بصمة الصورة، عشان نعرف إذا تغيّرت."""
        buf = ctypes.create_string_buffer(w * h * 4)
        head = struct.pack("IiiHHIIiiII", 40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        dc = self.user.GetDC(None)
        self.gdi.GetDIBits(dc, bmp, 0, h, buf, head, 0)
        self.user.ReleaseDC(None, dc)
        return zlib.crc32(buf)

    def cover(self, hwnd, bmp, x, y, w, h):
        """نافذة بسيطة فيها الصورة، فوق نافذة البرنامج، وما تاخذ الكتابة منها."""
        u = self.user
        owner = u.GetAncestor(hwnd, 2)
        # TOOLWINDOW | NOACTIVATE ، POPUP | SS_BITMAP | SS_REALSIZECONTROL
        win = u.CreateWindowExW(0x08000080, "STATIC", None, 0x80000000 | 0x0E | 0x40, x, y, w, h, owner, None, None, None)
        u.SendMessageW(win, 0x0172, None, bmp)  # STM_SETIMAGE
        u.SetWindowPos(win, None, x, y, w, h, 0x0010 | 0x0040)  # NOACTIVATE | SHOWWINDOW
        u.UpdateWindow(win)
        self.dwm.DwmFlush()  # ننتظر لين يطلع على الشاشة فعلًا
        return win


class Rows:
    """نرسم الجديد واللي تغيّر بس، والباقي يظل مكانه.

    كل صف له اسم وبصمة. لو البصمة نفسها ما نلمسه. ولو الصفوف كثيرة نرسمها على دفعات قصيرة.
    """

    BUDGET = 0.04  # ثواني للدفعة الوحدة

    def __init__(self, app, bg):
        self.app, self.list, self.bg = app, app.list, bg
        self.pool = {}    # (الصفحة، الاسم، الترتيب) -> (الإطار، البصمة)
        self.order = []   # المرصوص الحين
        self.page, self.from_end, self.on_place = None, False, None
        self.want, self.count, self.job = [], {}, None
        self.made = None  # الصف اللي انرسم الحين
        self.cv, self.bar = self.list._parent_canvas, self.list._scrollbar
        self.bar_job, self.bar_at = None, None
        self.cv.configure(yscrollcommand=self.scrolled)
        self.bar._canvas.update_idletasks = lambda: None
        self.drawn_width, self.size_job = 0, None
        self.cv.bind("<Configure>", self.resized, add="+")
        self.list.bind("<Configure>", lambda e: self.on_place and self.on_place(), add="+")

    def holder(self):
        """إطار لصف فيه قطع عادية (خانات كتابة أو صور). الصف العادي Card ما يحتاجه."""
        if self.made is None:
            self.made = tk.Frame(self.list, bg=self.bg)
        return self.made

    def width(self):
        return self.cv.winfo_width() if self.cv.winfo_width() > 50 else round(490 * scale_of(self.app.root))

    def resized(self, e):
        if self.size_job:
            self.list.after_cancel(self.size_job)
        self.size_job = self.list.after(120, self.new_width)

    def new_width(self):
        self.size_job = None
        if abs(self.width() - self.drawn_width) > 2 and not self.app.editing:
            self.app.refresh()

    # شريط التمرير الأصلي يعيد رسم النافذة كاملة من داخل نفسه، فيدخل في دوامة ويتجمد البرنامج.
    # نأجله شوي ونحدّثه مرة وحدة بس.
    def scrolled(self, a, b):
        self.bar_at = (float(a), float(b))
        if self.bar_job is None:
            self.bar_job = self.list.after(16, self.draw_bar)

    def draw_bar(self):
        at, now = self.bar_at, self.bar.get()
        if abs(at[0] - now[0]) + abs(at[1] - now[1]) > .0005:
            self.bar.set(*at)
        self.bar_job = None

    def begin(self, page):
        if self.job:
            self.list.after_cancel(self.job)
            self.job = None
        if page != self.page:
            self.cv.yview_moveto(0)
        if abs(self.width() - self.drawn_width) > 2:  # تغيّر عرض النافذة
            self.drawn_width = self.width()
            self.pool = {k: (h, None) for k, (h, _) in self.pool.items()}
        self.page, self.want, self.count = page, [], {}
        self.from_end, self.on_place = False, None

    def add(self, key, sig, build):
        n = self.count[key] = self.count.get(key, 0) + 1
        self.want.append(((self.page, key, n), sig, build))

    def spoil(self, key):
        """الصف هذا تغيّر شكله من غير بياناته، فنعيد رسمه المرة الجاية."""
        for k, (holder, _) in list(self.pool.items()):
            if k[1] == key:
                self.pool[k] = (holder, None)

    def end(self):
        keep = {k for k, _, _ in self.want}
        for k in [k for k in self.pool if k[0] == self.page and k not in keep]:
            self.pool.pop(k)[0].destroy()
        for k in self.order:
            if k not in keep and k in self.pool:
                self.pool[k][0].pack_forget()  # صفحة ثانية، نخليها جاهزة للرجعة
        self.order = [k for k in self.order if k in keep]
        self.step()

    def step(self):
        self.job = None
        todo = [w for w in self.want if w[0] not in self.pool or self.pool[w[0]][1] != w[1]]
        if self.from_end:
            todo.reverse()
        old, start, built = [], time.perf_counter(), 0
        for k, sig, build in todo:
            self.made = None
            build()
            holder = self.made
            if k in self.pool:
                old.append(self.pool[k][0])
                if k in self.order:
                    self.order.remove(k)
            self.pool[k] = (holder, sig)
            built += 1
            if time.perf_counter() - start > self.BUDGET:
                break
        self.place()
        for h in old:
            h.destroy()
        if self.on_place:
            self.on_place()
        if built < len(todo):
            self.job = self.list.after(5, self.step)

    def place(self):
        prev, i = None, 0
        for k, _, _ in self.want:
            if k not in self.pool:
                continue
            holder = self.pool[k][0]
            if i >= len(self.order) or self.order[i] != k:
                if k in self.order:
                    self.order.remove(k)
                where = {"after": prev} if prev else {"before": self.pool[self.order[0]][0]} if self.order else {}
                holder.pack(fill="x", **where)
                self.order.insert(i, k)
            prev, i = holder, i + 1
