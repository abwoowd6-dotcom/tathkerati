"""لوحة الرسم المشتركة: مربعات وأسهم وكلام وقلم. نفس الرسمة تطلع في الجوال."""
import math
import os
import time
import tkinter as tk
import tkinter.font as tkfont

import customtkinter as ctk

INKS = {"ink": None, "red": "#ff6b7a", "orange": "#f59342", "green": "#2fbf83", "blue": "#5b8cff", "purple": "#a97bff"}
TOOLS = (("move", "تحريك"), ("pen", "قلم"), ("arrow", "سهم"), ("box", "مربع"), ("text", "كلام"), ("erase", "ممحاة"))
HINTS = {
    "move": "اسحب الشي عشان تحركه، أو الفراغ عشان تتنقل. ضغطة على المربع أو الكلام تعدله",
    "pen": "اسحب الماوس وارسم. العجلة تقرّب وتبعّد",
    "arrow": "اسحب من البداية للنهاية",
    "box": "اسحب عشان ترسم المربع، وبعدها اكتب داخله",
    "text": "اضغط المكان اللي تبي تكتب فيه",
    "erase": "اضغط على الشي عشان ينمسح",
}
SIZE, LINE = 30, 42       # حجم الكلام والمسافة بين أسطره بمقاس الرسمة
LIMIT = 1200              # أرقام الخط الواحد، والأطول ينقسم عشان ما يتعدى حد السيرفر


def mix(a, b, k):
    """لون بين لونين."""
    pa, pb = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (a, b))
    return "#" + "".join(f"{round(x * k + y * (1 - k)):02x}" for x, y in zip(pa, pb))


def seg_dist(x, y, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / ((dx * dx + dy * dy) or 1)))
    return math.hypot(x - ax - t * dx, y - ay - t * dy)


def simplify(p, eps):
    """نقاط أقل بنفس الشكل."""
    n = len(p) // 2
    if n <= 2:
        return list(p)
    keep, stack = {0, n - 1}, [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        far, at = 0, -1
        for k in range(i + 1, j):
            d = seg_dist(p[k * 2], p[k * 2 + 1], p[i * 2], p[i * 2 + 1], p[j * 2], p[j * 2 + 1])
            if d > far:
                far, at = d, k
        if far > eps:
            keep.add(at)
            stack += [(i, at), (at, j)]
    return [v for k in sorted(keep) for v in (p[k * 2], p[k * 2 + 1])]


class Painter:
    """يرسم العناصر على أي Canvas: اللوحة الكبيرة والصور المصغرة."""

    def __init__(self, ui, rtl):
        self.ui, self.rtl = ui, rtl
        self.font = tkfont.Font(family=ui.FONT, size=-SIZE, weight="bold")

    def bounds(self, s):
        p = s["pts"]
        if s.get("tool") == "text":
            lines = str(s.get("text", "")).split("\n")
            return p[0] - max(self.font.measure(x) for x in lines), p[1] - SIZE, p[0], p[1] - SIZE + len(lines) * LINE
        return min(p[::2]), min(p[1::2]), max(p[::2]), max(p[1::2])

    def fit(self, strokes, w, h, pad):
        """(التكبير، س، ص) اللي يخلي الرسمة كلها تطلع."""
        if not strokes:
            return max(.55, min(w / 1600, h / 1000)), w / 2, h / 2
        bs = [self.bounds(s) for s in strokes]
        a, b, c, d = min(x[0] for x in bs), min(x[1] for x in bs), max(x[2] for x in bs), max(x[3] for x in bs)
        s = max(.02, min(1.2, (w - pad * 2) / max(c - a, 80), (h - pad * 2) / max(d - b, 80)))
        return s, w / 2 - (a + c) / 2 * s, h / 2 - (b + d) / 2 * s

    def draw(self, cv, s, view, back):
        u = self.ui
        z, ox, oy = view
        p = [v * z + (oy if i % 2 else ox) for i, v in enumerate(s["pts"])]
        color = INKS.get(s.get("color")) or u.TEXT
        width = max(1, (s.get("w") or 5) * z)
        font = (u.FONT, -max(1, round(SIZE * z)), "bold")
        tool = s.get("tool")
        if tool == "text":
            cv.create_text(p[0], p[1] - SIZE * z * 1.05, text=self.rtl(str(s.get("text", ""))), anchor="ne", justify="right",
                           fill=color, font=font)
        elif tool == "box":
            a, b, c, d = min(p[::2]), min(p[1::2]), max(p[::2]), max(p[1::2])
            r = min(18 * z, (c - a) / 2, (d - b) / 2)
            shape = [a + r, b, a + r, b, c - r, b, c - r, b, c, b, c, b + r, c, b + r, c, d - r, c, d - r, c, d, c - r, d, c - r, d,
                     a + r, d, a + r, d, a, d, a, d - r, a, d - r, a, b + r, a, b + r, a, b]
            cv.create_polygon(shape, smooth=True, fill=mix(color, back, .14), outline=color, width=width)
            if s.get("text"):
                wrap = max(60, (c - a) / z - 24)
                cv.create_text((a + c) / 2, (b + d) / 2, text=self.rtl(str(s["text"]), self.font, wrap), justify="center",
                               fill=u.TEXT, font=font)
        elif len(p) == 2:
            cv.create_oval(p[0] - width / 2, p[1] - width / 2, p[0] + width / 2, p[1] + width / 2, fill=color, outline="")
        else:
            cv.create_line(p, fill=color, width=width, capstyle="round", joinstyle="round")
            if tool == "arrow":
                x, y, g, h = p[-2], p[-1], math.atan2(p[-1] - p[1], p[-2] - p[0]), 26 * z
                cv.create_line(x - h * math.cos(g - .5), y - h * math.sin(g - .5), x, y,
                               x - h * math.cos(g + .5), y - h * math.sin(g + .5), fill=color, width=width,
                               capstyle="round", joinstyle="round")

    def hit(self, strokes, x, y, r):
        """آخر عنصر مرسوم تحت الماوس."""
        for s in reversed(strokes):
            a, b, c, d = self.bounds(s)
            if x < a - r or x > c + r or y < b - r or y > d + r:
                continue
            p = s["pts"]
            if s.get("tool") in ("text", "box") or len(p) == 2:
                return s
            if any(seg_dist(x, y, *p[i:i + 4]) <= r + (s.get("w") or 5) / 2 for i in range(0, len(p) - 2, 2)):
                return s
        return None


class BoardWindow:
    def __init__(self, view, board_id):
        self.view, self.team, self.ui, self.id = view, view.team, view.ui, board_id
        u = self.ui
        self.paint = view.painter
        self.tool = "move" if view.strokes(board_id) else "pen"
        self.color, self.undo_list = "ink", []
        self.act = self.now = self.v = None
        self.print = None
        w = self.win = ctk.CTkToplevel(view.app.root, fg_color=u.BG)
        root = view.app.root
        w.geometry(f"1000x700+{max(0, root.winfo_rootx() - 200)}+{max(0, root.winfo_rooty())}")
        w.minsize(720, 460)
        w.protocol("WM_DELETE_WINDOW", self.close)

        bar = ctk.CTkFrame(w, fg_color=u.CARD, corner_radius=0)
        bar.pack(fill="x")
        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=10)
        self.tools = {}
        for t, label in TOOLS:
            b = view.button(inner, label, lambda t=t: self.pick(tool=t), width=62)
            b.pack(side="right", padx=(6, 0))
            self.tools[t] = b
        view.button(inner, "تراجع", self.undo, width=62).pack(side="right", padx=(18, 0))
        self.inks = {}
        for k, c in INKS.items():
            b = ctk.CTkButton(inner, text="", width=28, height=28, corner_radius=14, fg_color=c or u.TEXT, hover_color=c or u.TEXT,
                              border_color=u.ACCENT, command=lambda k=k: self.pick(color=k))
            b.pack(side="right", padx=(8 if k != "ink" else 0, 0))
            self.inks[k] = b
        view.button(inner, "💬", lambda: (view.app.show(), view.open_chat(self.id)), width=40).pack(side="left")
        view.button(inner, "كل الرسمة", self.fit, width=80).pack(side="left", padx=6)
        self.hint = ctk.CTkLabel(w, text="", font=u.font(12), text_color=u.MUTED)
        self.hint.pack(side="bottom", pady=6)
        cv = self.cv = tk.Canvas(w, bg=u.BG, highlightthickness=0)
        cv.pack(fill="both", expand=True)
        cv.bind("<ButtonPress-1>", self.down)
        cv.bind("<B1-Motion>", self.drag)
        cv.bind("<ButtonRelease-1>", self.up)
        cv.bind("<MouseWheel>", lambda e: self.zoom(e.x, e.y, 1.12 if e.delta > 0 else 1 / 1.12))
        cv.bind("<Configure>", lambda e: self.redraw())
        for key in ("<Control-z>", "<Command-z>") if u.IS_MAC else ("<Control-z>",):
            w.bind(key, lambda e: self.undo())
        w.bind("<Escape>", lambda e: self.close())
        self.pick()
        w.after(150, self.raise_)
        w.after(300, self.icon)  # customtkinter يغيّر الأيقونة بعد ما تفتح النافذة

    def icon(self):
        if self.win.winfo_exists() and not self.ui.IS_MAC and os.path.exists(self.ui.ICON_FILE):
            self.win.iconbitmap(self.ui.ICON_FILE)

    def raise_(self):
        if self.win.winfo_exists():
            self.win.lift()
            self.win.focus_force()

    def close(self):
        self.view.boards.pop(self.id, None)
        self.win.destroy()

    def pick(self, tool=None, color=None):
        u = self.ui
        self.tool, self.color = tool or self.tool, color or self.color
        for t, b in self.tools.items():
            b.configure(fg_color=u.ACCENT if t == self.tool else u.FIELD)
        for k, b in self.inks.items():
            b.configure(border_width=3 if k == self.color else 0)
        self.hint.configure(text=HINTS[self.tool])
        self.cv.configure(cursor={"move": "fleur", "text": "xterm", "erase": "X_cursor"}.get(self.tool, "crosshair"))

    # ---------- رسم ----------
    def refresh(self):
        """تنادى لما يجي جديد. ما نعيد الرسم لو ما تغيّر شي."""
        now = repr((self.team.items.get(self.id), self.view.strokes(self.id)))
        if now != self.print:
            self.redraw()

    def fit(self):
        self.v = None
        self.redraw()

    def redraw(self):
        cv, strokes = self.cv, self.view.strokes(self.id)
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 10 or h < 10:
            return
        self.v = self.v or list(self.paint.fit(strokes, w, h, 40))
        self.print = repr((self.team.items.get(self.id), strokes))
        self.win.title(self.team.items.get(self.id, {}).get("name", "رسمة"))
        cv.delete("all")
        z, ox, oy = self.v
        step = 60 * z
        while step < 26:
            step *= 2
        dot = self.ui.FIELD_HOVER
        for i in range(int(w / step) + 2):
            for j in range(int(h / step) + 2):
                x, y = ox % step + (i - 1) * step, oy % step + (j - 1) * step
                cv.create_rectangle(x, y, x + 1, y + 1, outline=dot)
        moving = (self.now or {}).get("id")
        for s in strokes:
            if s["id"] != moving:
                self.paint.draw(cv, s, self.v, self.ui.BG)
        self.draw_now()

    def draw_now(self):
        """الشي اللي قاعد ترسمه، فوق الباقي بدون ما نعيد كل شي."""
        cv = self.cv
        cv.delete("now")
        if self.now:
            before = set(cv.find_all())
            self.paint.draw(cv, self.now, self.v, self.ui.BG)
            for i in set(cv.find_all()) - before:
                cv.addtag_withtag("now", i)

    # ---------- الماوس ----------
    def world(self, e):
        z, ox, oy = self.v
        return (e.x - ox) / z, (e.y - oy) / z

    def zoom(self, cx, cy, k):
        z, ox, oy = self.v
        n = max(.05, min(4, z * k))
        self.v = [n, cx - (cx - ox) / z * n, cy - (cy - oy) / z * n]
        self.redraw()

    def erase(self, x, y):
        s = self.paint.hit(self.view.strokes(self.id), x, y, 10 / self.v[0])
        if s:
            sid = s.pop("id")
            self.undo_list.append(("back", s))
            self.team.remove(sid)
            self.redraw()

    def down(self, e):
        x, y = self.world(e)
        self.act = {"x": x, "y": y, "ex": e.x, "ey": e.y, "v": list(self.v), "far": False, "hit": None}
        if self.tool == "pen":
            self.now = {"tool": "pen", "color": self.color, "w": 5, "pts": [x, y]}
        elif self.tool in ("arrow", "box"):
            self.now = {"tool": self.tool, "color": self.color, "w": 5, "pts": [x, y, x, y]}
        elif self.tool == "move":
            self.act["hit"] = self.paint.hit(self.view.strokes(self.id), x, y, 10 / self.v[0])
        elif self.tool == "erase":
            self.erase(x, y)

    def drag(self, e):
        a = self.act
        if not a:
            return
        x, y = self.world(e)
        a["far"] = a["far"] or math.hypot(e.x - a["ex"], e.y - a["ey"]) > 5
        if self.tool == "erase":
            self.erase(x, y)
        elif self.tool == "move" and a["far"]:
            if a["hit"]:
                first = self.now is None
                self.now = {**a["hit"], "pts": [v + (y - a["y"] if i % 2 else x - a["x"]) for i, v in enumerate(a["hit"]["pts"])]}
                self.redraw() if first else self.draw_now()
            else:
                self.v = [a["v"][0], a["v"][1] + e.x - a["ex"], a["v"][2] + e.y - a["ey"]]
                self.redraw()
        elif self.now:
            if self.tool == "pen":
                self.now["pts"] += [x, y]
            else:
                self.now["pts"][2:] = [x, y]
            self.draw_now()

    def up(self, e):
        a, now = self.act, self.now
        self.act = self.now = None
        if not a:
            return
        if now and self.tool == "pen":
            p = whole(simplify(now["pts"], .6 / self.v[0]))
            i = 0
            while i == 0 or i < len(p) - 2:
                self.save(tool="pen", pts=p[i:i + LIMIT])
                i += LIMIT - 2
        elif now and self.tool == "arrow" and a["far"]:
            self.save(tool="arrow", pts=whole(now["pts"]))
        elif now and self.tool == "box" and a["far"]:
            sid = self.save(tool="box", pts=whole(now["pts"]))
            self.view.write("وش تكتب داخله؟", "", lambda t: t and self.edit(sid, text=t[:300]), self.win)
        elif self.tool == "text":
            at = whole([a["x"], a["y"]])
            self.view.write("وش تكتب؟", "", lambda t: t and self.save(tool="text", pts=at, text=t[:300]), self.win)
        elif self.tool == "move" and a["hit"]:
            h = a["hit"]
            if now:
                self.undo_list.append(("was", h["id"], {"pts": h["pts"]}))
                self.edit(h["id"], pts=whole(now["pts"]))
            elif h.get("tool") in ("box", "text"):
                def done(t):
                    if t and t != h.get("text"):
                        self.undo_list.append(("was", h["id"], {"text": h.get("text", "")}))
                        self.edit(h["id"], text=t[:300])
                self.view.write("تعديل الكلام", h.get("text", ""), done, self.win)
        self.redraw()

    # ---------- حفظ ----------
    def save(self, **data):
        sid = self.team.add("stroke", board=self.id, color=self.color, w=5,
                            order=round(time.time() * 1000), **data)  # الأحدث فوق
        self.undo_list.append(("add", sid))
        self.redraw()
        return sid

    def edit(self, sid, **patch):
        if sid in self.team.items:  # يمكن واحد ثاني مسحه
            self.team.change(sid, patch)
        self.redraw()

    def undo(self):
        if not self.undo_list:
            return
        what, *rest = self.undo_list.pop()
        if what == "add":
            self.team.remove(rest[0])
        elif what == "back":
            self.team.change(self.view.new_id(), rest[0])
        else:
            self.edit(rest[0], **rest[1])
        self.redraw()


def whole(p):
    return [max(-20000, min(20000, round(v))) for v in p]
