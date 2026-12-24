"""قسم الفريق: شات وتنبيهات وخطة ورسم مشترك بين أعضاء الفريق.

منفصل تمامًا عن التذكيرات الخاصة: له جداول ثانية في السيرفر وملف ثاني هنا (team.json).
"""
import copy
import json
import os
import re
import threading
import time
import tkinter as tk
import urllib.request
import uuid
import webbrowser
from datetime import datetime, timedelta, timezone
from tkinter import messagebox
from urllib.parse import quote

import customtkinter as ctk

import board
import cards
import cloud

TEAM_EVERY = 20  # ثواني بين كل تحديث لأسماء الأعضاء
MAX_TITLE, MAX_NOTE = 300, 4000
PAGE = 1000      # أكثر عدد يعطيه السيرفر في المرة
PUSH_MODES = (("all", "كل شي"), ("important", "المهم بس (تنبيه لك أو مهمة عليك)"), ("off", "بدون"))
CHAT_PAGE = 30   # كم رسالة تطلع في الشات


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id():
    return uuid.uuid4().hex


def lines_of(text):
    """كل سطر مهمة، عشان تقدر تلصق الخطة كاملة مرة وحدة."""
    rows = (line.strip().lstrip("-*•▪– \t").strip()[:MAX_TITLE] for line in text.splitlines())
    return [r for r in rows if r]


def error_text(err):
    m = str(err).lower()
    if "wrong code" in m:
        return "الكود غلط، تأكد منه"
    if "already in a team" in m:
        return "أنت داخل فريق من قبل"
    if "owner cannot leave" in m:
        return "أنت صاحب الفريق، ما تقدر تطلع وفيه أحد غيرك"
    if "owner only" in m:
        return "بس صاحب الفريق يقدر يطلّع أحد"
    if "check constraint" in m:
        return "الاسم طويل أو فاضي"
    return cloud.auth_message(err)


def net_text(err):
    return error_text(err) if isinstance(err, cloud.AuthError) else "ما قدرت أتصل، تأكد من النت"


class Team:
    """البيانات والمزامنة. نفس فكرة cloud.py: نسخة على الجهاز وطابور للي ما انرفع."""

    def __init__(self, cl, app_dir):
        self.cloud = cl
        self.file = os.path.join(app_dir, "team.json")
        self.lock = threading.RLock()
        self.on_change = None
        self._checked = 0.0
        self.fresh = []        # رسائل ومهام جديدة تستاهل إشعار
        self._push_ready = False
        self._ping = False     # انحفظ شي لازم يوصل إشعاره لأصحابي
        self._pending = False  # فيه جديد والواجهة لسا ما درت عنه
        self._clear()
        st = cloud.Cloud._read(self.file, {})
        if st.get("team"):
            self.team, self.items = st["team"], st.get("items", {})
            self.queue, self.since = st.get("queue", {}), st.get("since")
            self.state = "ok"

    def _clear(self):
        self.team = None
        self.items = {}     # id -> البيانات
        self.queue = {}     # id -> {"data": الحقول اللي تغيّرت, "deleted": bool}
        self.since = None
        self.state = "loading"  # loading / setup / none / ok

    def _save(self):
        cloud.Cloud._write(self.file, {"team": self.team, "items": self.items,
                                       "queue": self.queue, "since": self.since})

    def logout(self):
        with self.lock:
            self._clear()
            self._checked = 0.0
            try:
                os.remove(self.file)
            except OSError:
                pass

    # ---------- قراءة ----------
    @property
    def me(self):
        return (self.team or {}).get("me")

    def members(self):
        return (self.team or {}).get("members") or []

    def name_of(self, uid):
        return next((m["name"] for m in self.members() if m["id"] == uid), "عضو سابق" if uid else "")

    def of_kind(self, kind):
        with self.lock:
            rows = [{**d, "id": k} for k, d in self.items.items() if d.get("kind") == kind]
        return sorted(rows, key=lambda i: (i.get("order", 0), i.get("at", ""), i["id"]))

    def notes(self):
        """رسائل الشات بالترتيب، واللي لسا ما انرفعت في الآخر."""
        return sorted(self.of_kind("note"), key=lambda n: (n["id"] in self.queue, n.get("at") or "", n.get("order", 0)))

    def seen_at(self, uid):
        return self.items.get(f"seen-{uid}", {}).get("at") or ""

    def unread(self):
        if self.state != "ok":
            return []
        mine = self.seen_at(self.me)
        return [n for n in self.of_kind("note") if n.get("by") != self.me and (n.get("at") or "") > mine]

    def mark_seen(self, shown):
        """نعلّم إني شفت الجديد، لو كله طلع قدامي (shown=None يعني الشات كامل). يرجّع True لو تغيّر شي."""
        new = self.unread()
        if not new or (shown is not None and any(n["id"] not in shown for n in new)):
            return False
        self.change(f"seen-{self.me}", {"kind": "seen", "at": max(n["at"] for n in new)})
        return True

    def for_me(self, n):
        return n.get("alert") in ("all", self.me)

    def working(self, uid):
        """حالة «شغال الآن» لو مفعّلها. اللي نسي يطفّيها تنطفي بعد 8 ساعات."""
        s = self.items.get(f"status-{uid}") or {}
        return s if s.get("on") is True and self._age(s.get("since")) < 8 * 3600 else None

    @staticmethod
    def _age(iso):
        try:
            return (datetime.now(timezone.utc) - datetime.strptime((iso or "")[:19] + "+0000", "%Y-%m-%dT%H:%M:%S%z")).total_seconds()
        except ValueError:
            return float("inf")

    def set_working(self, on, text=""):
        self.change(f"status-{self.me}", {"kind": "status", "on": on, "text": text, "since": now_iso()})

    def preview(self, n):
        """كلام الرسالة، أو إنها صورة."""
        return n.get("text") or ("📷 صورة" if n.get("photos") else "")

    def about(self, id_):
        """اسم الشي اللي الرسالة عنه."""
        if not id_:
            return ""
        if id_ == "plan":
            return "الخطة"
        it = self.items.get(id_)
        return (it.get("title") or it.get("name") or "") if it else "شي انحذف"

    # ---------- تعديل ----------
    def change(self, id_, patch):
        if patch["kind"] in ("note", "task") or patch.get("on") if "kind" in patch else patch.get("who") or patch.get("status") == "done":
            self._ping = True
        with self.lock:
            self.items[id_] = {**self.items.get(id_, {}), **patch}  # نسخة جديدة، ما نعدل القديمة
            q = self.queue.setdefault(id_, {"data": {}, "deleted": False})
            q["data"].update(patch)
            self._save()
        self.cloud._wake.set()

    def add(self, kind, **data):
        id_ = new_id()
        self.change(id_, {"kind": kind, "by": self.me, "at": now_iso(), **data})
        return id_

    def remove(self, *ids):
        with self.lock:
            for id_ in ids:
                self.items.pop(id_, None)
                self.queue[id_] = {"data": {}, "deleted": True}
            self._save()
        self.cloud._wake.set()

    # ---------- الفريق نفسه ----------
    def _rpc(self, fn, **args):
        return cloud._request("POST", f"/rest/v1/rpc/{fn}", args, self.cloud._token())

    def _set_team(self, team):
        with self.lock:
            changed = team != self.team or self.state in ("loading", "setup")
            if (team or {}).get("id") != (self.team or {}).get("id"):
                self._clear()
            self.team, self.state = team, "ok" if team else "none"
            self._checked = time.time()
            self._save()
        return changed

    def create(self, name, member):
        self._set_team(self._rpc("team_create", p_name=name, p_member=member))
        self.cloud._wake.set()

    def join(self, code, member):
        self._set_team(self._rpc("team_join", p_code=code, p_member=member))
        self.cloud._wake.set()

    def kick(self, uid):
        self._set_team(self._rpc("team_remove", p_user=uid))

    # ---------- المزامنة (تنادى من خيط cloud) ----------
    def sync(self):
        changed = False
        try:
            if time.time() - self._checked > TEAM_EVERY:
                changed = self._set_team(self._rpc("my_team"))
            if self.team:
                changed = self._push() or changed
                changed = self._pull() or changed
        except cloud.AuthError:
            self._checked = 0.0  # يمكن طلع من الفريق: نتأكد المرة الجاية
            if not self.cloud.session:
                raise
        except OSError as e:
            if "could not find the function" in str(e).lower() and self.state != "ok":
                changed, self.state = self.state != "setup", "setup"
            elif not changed:
                return
        finally:
            self._pending = self._pending or changed
            if self._pending and self.on_change:
                try:
                    self.on_change()
                    self._pending = False
                except RuntimeError:
                    pass  # النافذة لسا تفتح، نعيدها الدورة الجاية

    def _push(self):
        with self.lock:
            batch, tid = copy.deepcopy(self.queue), self.team["id"]
        if not batch:
            return False
        self._rpc("team_save", p_team=tid, p_items=[{"id": k, **v} for k, v in batch.items()])
        with self.lock:
            for k, v in batch.items():
                if self.queue.get(k) == v:
                    del self.queue[k]
            self._save()
        if self._ping:
            self._ping = False
            threading.Thread(target=self._send_push, daemon=True).start()
        return any(v["data"].get("kind") == "note" for v in batch.values())  # عشان تروح علامة "تنرسل"

    def _send_push(self):
        """نخلي السيرفر يرسل إشعارات الجوال الحين. لو ما وصل النداء، يرسلها بنفسه بعد دقيقة."""
        try:
            if not self._push_ready:  # النسخة القديمة في السيرفر تفهم النداء على إنه "تجربة تنبيه"
                req = urllib.request.Request(cloud.URL + "/functions/v1/push", method="OPTIONS")
                with urllib.request.urlopen(req, timeout=10, context=cloud.SSL_CTX) as res:
                    self._push_ready = int(res.headers.get("x-push-version") or 0) >= 2
            if self._push_ready:
                cloud._request("POST", "/functions/v1/push", {"team": True}, self.cloud._token())
        except (cloud.AuthError, OSError, ValueError):
            pass

    def _pull(self):
        with self.lock:
            tid, since = self.team["id"], self.since
        q = f"team_id=eq.{tid}&select=id,data,deleted,updated_at,updated_by&order=updated_at.asc,id.asc&limit={PAGE}"
        if since:
            # نرجع نص دقيقة: لو اثنين حفظوا بنفس اللحظة ما يفوتنا واحد منهم
            t = datetime.strptime(since[:19], "%Y-%m-%dT%H:%M:%S") - timedelta(seconds=30)
            q += "&updated_at=gte." + quote(t.strftime("%Y-%m-%dT%H:%M:%SZ"))
        rows, page = [], None
        while page is None or len(page) == PAGE:
            page = cloud._request("GET", f"/rest/v1/team_items?{q}&offset={len(rows)}", token=self.cloud._token()) or []
            rows += page
        with self.lock:
            if not self.team or self.team["id"] != tid:
                return False
            if not rows:
                # فريق جديد وفاضي: أول رسالة تجي بعد كذا تعتبر جديدة ولها إشعار
                self.since = self.since or "2000-01-01T00:00:00Z"
                return False
            before = dict(self.items)
            for r in rows:
                mine = self.queue.get(r["id"])
                if r["deleted"] or (mine and mine["deleted"]):
                    self.items.pop(r["id"], None)
                else:
                    self.items[r["id"]] = {**r["data"], **(mine["data"] if mine else {})}
            self.since = rows[-1]["updated_at"]
            if self.items == before:
                return False
            self._save()
            if since:  # أول مرة ينزل فيها كل شي ما نعتبره جديد
                self.fresh += self._find_fresh(rows, before)
            return True

    def _find_fresh(self, rows, before):
        out = []
        for r in rows:
            d, was = self.items.get(r["id"]), before.get(r["id"])
            if not d or r.get("updated_by") == self.me:
                continue
            if d.get("kind") == "note":
                if was is None and d.get("by") != self.me and (d.get("at") or "") > self.seen_at(self.me):
                    out.append({"type": "note", "id": r["id"], "by": d.get("by"), "loud": self.for_me(d) or self._reply_to_me(d),
                                "reply": self._reply_to_me(d), "about": self.about(d.get("about")), "text": self.preview(d)})
            elif d.get("kind") == "status":
                old = was or {}
                if r["id"] != f"status-{self.me}" and d.get("on") is True and self._age(d.get("since")) < 900 \
                        and not (old.get("on") is True and old.get("since") == d.get("since")):
                    out.append({"type": "working", "id": r["id"], "by": r["id"][7:], "loud": False,
                                "text": d.get("text") or "إذا أنت فاضي، تعال اشتغلوا مع بعض"})
            elif d.get("kind") == "task":
                if d.get("who") == self.me and (was or {}).get("who") != self.me:
                    out.append({"type": "assigned", "id": r["id"], "by": r.get("updated_by"), "loud": True, "text": d.get("title", "")})
                elif was and d.get("status") == "done" and was.get("status") != "done":
                    out.append({"type": "done", "id": r["id"], "by": d.get("done_by"), "loud": False, "text": d.get("title", "")})
        return out

    def _reply_to_me(self, d):
        return bool(d.get("reply")) and self.items.get(d["reply"], {}).get("by") == self.me

    def take_fresh(self):
        with self.lock:
            out, self.fresh = self.fresh, []
        return out


class TeamView:
    """واجهة القسم داخل نافذة البرنامج. ui = ملف البرنامج الرئيسي (الألوان والخطوط)."""

    def __init__(self, app, team, ui):
        self.app, self.team, self.ui = app, team, ui
        self.view = "الشات"
        self.chat_about = None   # اللي معروض في الشات: None = الكل، "!alert" = التنبيهات
        self.chat_max = CHAT_PAGE
        self.older_asked = False
        self.scroll_job, self.down_until = None, 0.0
        self.new_line = None
        self.stick = True        # نزّل الشات لآخر رسالة
        self.msg_about = None
        self.msg_alert = None
        self.chips_sig = None
        self.shown = None        # بصمة آخر رسم، عشان ما نعيده لو ما تغيّر شي يخصه
        self.toast = None
        self.toast_job = None
        self.toast_items = []
        self.boards = {}         # نوافذ الرسم المفتوحة
        self.who = None          # تصفية بعضو (None = الكل)
        self.new_phase = None
        self.new_who = None
        self.painter = board.Painter(ui, rtl)
        self.on_screen = set()  # الرسائل المعروضة
        self.build()
        app.root.bind_all("<MouseWheel>", self.wheel, add="+")

    def wheel(self, e):
        self.down_until = 0.0

    # ---------- بناء ----------
    def button(self, parent, text, cmd, main=False, **kw):
        u = self.ui
        o = dict(height=36, width=10, corner_radius=12, font=u.font(13, "bold" if main else "normal"),
                 fg_color=u.ACCENT if main else u.FIELD, hover_color=u.ACCENT_HOVER if main else u.FIELD_HOVER,
                 text_color=u.TEXT)
        o.update(kw)
        return ctk.CTkButton(parent, text=text, command=cmd, **o)

    def build(self):
        u, a = self.ui, self.app
        self.form = ctk.CTkFrame(a.form_holder, fg_color="transparent")
        # لو الخانات مخفية، الإطار الفاضي يحتفظ بارتفاعه القديم، فنحط فيه شي صغير يصغّره
        self.gaps = [ctk.CTkFrame(h, height=1, fg_color="transparent") for h in (a.form_holder, a.sub_holder)]
        self.task_form = ctk.CTkFrame(self.form, corner_radius=18, fg_color=u.CARD)
        self.title = a.entry(self.task_form, "مهمة للفريق (أو الصق الخطة، كل سطر مهمة)", self.add_tasks)
        row = ctk.CTkFrame(self.task_form, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 16))
        self.button(row, "＋  إضافة", self.add_tasks, main=True, width=100, height=40).pack(side="right")
        self.who_btn = self.button(row, "", lambda: self.pick_menu(self.who_btn, "who"), height=40)
        self.who_btn.pack(side="left")
        self.phase_btn = self.button(row, "", lambda: self.pick_menu(self.phase_btn, "phase"), height=40)
        self.phase_btn.pack(side="left", padx=8)

        self.build_composer()
        self.badge = ctk.CTkLabel(a.main_tabs, text="", height=18, corner_radius=9, fg_color=u.RED,
                                  text_color="#1a0508", font=u.font(11, "bold"))

        self.bar = ctk.CTkFrame(a.sub_holder, fg_color="transparent")
        self.tabs = a.seg(self.bar, ["الرسم", "الخطة", "الشات"], self.show_view, height=34)
        self.tabs.set(self.view)
        self.tabs.pack(fill="x")
        self.chips = ctk.CTkFrame(self.bar, fg_color="transparent", height=36)
        self.chips.pack(fill="x", pady=(10, 0))

    def build_composer(self):
        """خانة الكتابة تحت الشات."""
        u = self.ui
        f = self.composer = ctk.CTkFrame(self.app.root, corner_radius=18, fg_color=u.CARD)
        top = ctk.CTkFrame(f, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 8))
        self.about_btn = self.button(top, "", lambda: self.popup(
            self.about_menu(self.msg_about, self.set_msg_about), self.about_btn), height=30, corner_radius=15)
        self.about_btn.pack(side="right")
        self.alert_btn = self.button(top, "", self.alert_menu, height=30, corner_radius=15)
        self.alert_btn.pack(side="right", padx=8)
        row = ctk.CTkFrame(f, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 14))
        self.button(row, "إرسال", self.send, main=True, width=74, height=44).pack(side="left", anchor="s")
        self.note = ctk.CTkTextbox(row, height=60, corner_radius=12, fg_color=u.FIELD, font=u.font(14),
                                   text_color=u.TEXT, wrap="word")
        self.note.pack(side="right", fill="x", expand=True, padx=(10, 0))
        self.note._textbox.tag_configure("rtl", justify="right")
        self.note.bind("<KeyRelease>", lambda e: self.note._textbox.tag_add("rtl", "1.0", "end"))
        self.note.bind("<Return>", self.enter)

    def enter(self, e):
        if e.state & 1:  # Shift: سطر جديد
            return None
        self.send()
        return "break"

    def pack_forget(self):
        """نطلع من القسم ونرجّع كل شي مكانه."""
        self.form.pack_forget()
        self.bar.pack_forget()
        self.composer.pack_forget()
        self.shown = None
        self.stick, self.new_line = True, None  # لما نرجع للشات نفتح على آخر رسالة
        for g in self.gaps:
            g.pack_forget()
        self.show_progress(True)
        self.canvas().yview_moveto(0)

    def show_progress(self, on):
        if on and not self.app.prog.winfo_manager():
            self.app.prog.pack(fill="x", padx=26, pady=(12, 0), before=self.app.form_holder)
        elif not on:
            self.app.prog.pack_forget()

    def canvas(self):
        return self.app.list._parent_canvas

    def show_view(self, view):
        self.app.curtain.close()
        self.view = view
        self.tabs.set(view)
        self.stick, self.new_line = True, None
        self.canvas().yview_moveto(0)
        self.app.refresh()

    def open_chat(self, about=None):
        self.chat_about, self.chat_max = about, CHAT_PAGE
        if about != "!alert":
            self.msg_about = about
        self.show_view("الشات")

    def focus(self):
        if self.view != "الرسم":
            (self.title if self.view == "الخطة" else self.note).focus()

    def print_of(self):
        """اللي يهم الشاشة الحالية بس: لو صاحبك يرسم، ما يحتاج نعيد رسم الخطة."""
        t = self.team
        with t.lock:
            kinds = {"الرسم": ("board", "stroke", "note")}.get(self.view, ("note", "seen", "task", "phase", "topic", "board"))
            rows = {k: d for k, d in t.items.items() if d.get("kind") in kinds}
            wait = [k for k in t.queue if t.items.get(k, {}).get("kind") == "note"]
            return json.dumps([t.team, t.state, rows, wait], sort_keys=True)

    def stale(self):
        return self.shown != self.print_of()

    # ---------- رسم ----------
    def render(self):
        t, u = self.team, self.ui
        ready = self.app.cloud.logged_in and t.state == "ok"
        for w in [w for i, w in self.boards.items() if i not in t.items]:
            w.close()  # انحذفت الرسمة أو طلعنا من الفريق
        if not ready:
            self.pack_forget()
            for g in self.gaps:
                g.pack()
        elif not self.bar.winfo_manager():
            self.gaps[1].pack_forget()
            self.bar.pack(fill="x", pady=(12, 0))
        tasks = t.of_kind("task")
        done = sum(1 for i in tasks if i.get("status") == "done")
        self.app.prog_title.configure(text=t.team["name"] if ready else "الفريق")
        self.app.prog_count.configure(text=f"خلّصتوا {done} من {len(tasks)}" if ready and tasks else "")
        self.app.bar.set(done / len(tasks) if ready and tasks else 0)
        if not self.app.cloud.logged_in:
            self.app.empty("سجّل دخول أول عشان تفتح قسم الفريق")
            self.app.rows.add("login", 1, lambda: self.button(
                self.app.box, "تسجيل الدخول", self.app.open_login, main=True).pack())
        elif t.state == "loading":
            self.app.empty("لحظة...")
        elif t.state == "setup":
            self.app.empty("قسم الفريق لسا ما تفعّل على السيرفر")
        elif t.state == "none":
            self.render_join()
        else:
            self.paint_form()
            self.paint_chips(tasks)
            if len(t.members()) == 1:
                self.app.rows.add("code", 1, lambda: self.button(
                    self.app.box, "انسخ كود الدخول وأرسله لأصحابك", lambda: self.copy(self.code()),
                    text_color=u.ACCENT).pack(fill="x", pady=(4, 6), padx=(0, 4)))
            {"الخطة": lambda: self.render_plan(tasks), "الرسم": self.render_boards}.get(self.view, self.render_chat)()
        self.shown = self.print_of()

    def render_join(self):
        u = self.ui
        self.app.editing = True  # عشان التحديث التلقائي ما يمسح اللي تكتبه
        field = dict(height=42, corner_radius=12, fg_color=u.FIELD, border_width=0, justify="right",
                     font=u.font(14), text_color=u.TEXT)

        def card(title, sub, hints, label, action):
            c = ctk.CTkFrame(self.app.box, corner_radius=16, fg_color=u.CARD)
            c.pack(fill="x", pady=6, padx=(0, 4))
            ctk.CTkLabel(c, text=title, font=u.font(17, "bold"), text_color=u.TEXT, anchor="e").pack(
                fill="x", padx=18, pady=(14, 0))
            ctk.CTkLabel(c, text=sub, font=u.font(12), text_color=u.MUTED, anchor="e").pack(fill="x", padx=18)
            es = [ctk.CTkEntry(c, placeholder_text=h, **field) for h in hints]
            for e in es:
                e.pack(fill="x", padx=18, pady=(8, 0))
            msg = ctk.CTkLabel(c, text="", font=u.font(12, "bold"), text_color=u.RED, anchor="e")

            def go(ev=None):
                vals = [e.get().strip() for e in es]
                if not all(vals):
                    msg.configure(text="عبّ الخانتين")
                    return
                msg.configure(text="لحظة...")

                def done(err):
                    if err and msg.winfo_exists():
                        msg.configure(text=net_text(err))
                    elif not err:
                        self.app.refresh()
                self.app.background(lambda: action(*vals), done)

            es[-1].bind("<Return>", go)
            self.button(c, label, go, main=True, height=40).pack(fill="x", padx=18, pady=(12, 0))
            msg.pack(fill="x", padx=18, pady=(4, 8))

        for args in (("عندي كود", "خذ الكود من صاحبك اللي سوا الفريق", ["الكود", "اسمك"], "دخول الفريق", self.team.join),
                     ("فريق جديد", "تسويه أنت وترسل الكود لأصحابك", ["اسم الفريق", "اسمك"], "سوّ الفريق", self.team.create)):
            self.app.rows.add(args[0], 1, lambda args=args: card(*args))

    def paint_form(self):
        plan, chat = self.view == "الخطة", self.view == "الشات"
        self.show_progress(plan)
        # ما نعيد رسم الخانة وأنت تكتب فيها
        if plan and not self.form.winfo_manager():
            self.gaps[0].pack_forget()
            self.task_form.pack(fill="x")
            self.form.pack(fill="x")
        elif not plan:
            self.form.pack_forget()
            self.gaps[0].pack()
        if chat and not self.composer.winfo_manager():
            self.composer.pack(side="bottom", fill="x", padx=26, pady=(0, 10), before=self.app.list._parent_frame)
        elif not chat:
            self.composer.pack_forget()
        self.paint_composer()
        phases = {p["id"]: p["name"] for p in self.team.of_kind("phase")}
        if self.new_phase not in phases:
            self.new_phase = None
        self.phase_btn.configure(text="▾  " + short(phases.get(self.new_phase, "بدون مرحلة")))
        self.who_btn.configure(text="▾  " + (short(self.team.name_of(self.new_who)) or "بدون مسؤول"))

    def paint_chips(self, tasks):
        u = self.ui
        about = self.team.items.get(self.chat_about, {})
        sig = repr((self.app.sub_holder.winfo_width(), self.view, self.who, self.chat_about, about.get("name"), about.get("title"), self.team.members(),
                    [(i.get("who"), i.get("status") == "done") for i in tasks] if self.view == "الخطة" else
                    [(n.get("alert")) for n in self.team.unread()]))
        if sig == self.chips_sig:
            return
        self.chips_sig = sig
        for w in self.chips.winfo_children():
            w.destroy()
        k = cards.scale_of(self.app.root)
        c = self.bar_card = self.app.card(max(self.app.sub_holder.winfo_width(), round(488 * k)) / k, self.chips)
        c.pack(fill="x")
        self.chip_x = c.width
        if self.view == "الخطة":
            left = {}
            for i in tasks:
                if i.get("status") != "done":
                    left[i.get("who")] = left.get(i.get("who"), 0) + 1
            self.chip("الكل", self.who is None, sum(left.values()), lambda: self.pick_who(None))
            for m in self.team.members():
                self.chip("لي" if m["id"] == self.team.me else short(m["name"], 10), self.who == m["id"], left.get(m["id"], 0),
                          lambda uid=m["id"]: self.pick_who(uid))
        elif self.view == "الشات":
            self.chat_chips()
        elif self.view == "الرسم":
            self.chip("＋  رسمة جديدة", True, 0, self.add_board)
        x = c.button(0, 0, "👥", self.team_menu, u.MUTED, w=36, h=32, back=u.BG) + 6
        if self.view == "الخطة":
            c.button(x, 0, rtl("＋  مرحلة"), self.add_phase, u.MUTED, h=32, back=u.BG, line=u.FIELD_HOVER)
        c.done(33)

    def chip(self, text, on, n, cmd):
        u = self.ui
        self.chip_x = self.bar_card.button(self.chip_x, 0, rtl(f"{text}  {n}" if n else text), cmd, "#0d0e13" if on else u.TEXT,
                                           fill=u.ACCENT if on else u.FIELD, h=32, side="right") - 6

    def pick_who(self, uid):
        self.app.curtain.close()
        self.who = uid
        self.app.refresh()

    def render_plan(self, tasks):
        u = self.ui
        phases = self.team.of_kind("phase")
        ids = {p["id"] for p in phases}
        shown = [i for i in tasks if self.who is None or i.get("who") == self.who]
        if not tasks and not phases:
            self.app.empty(rtl("ما فيه خطة للحين\nأضف مرحلة، أو اكتب مهمة من فوق"))
            return
        if not shown and self.who is not None:
            self.app.empty("ما فيه مهام عليه")
            return
        rank = {"doing": 0, "todo": 1, "done": 2}
        for p in phases + [None]:
            every = [i for i in tasks if (i.get("phase") == p["id"] if p else i.get("phase") not in ids)]
            group = [i for i in every if i in shown]
            if not group and (p is None or self.who is not None):
                continue
            n = sum(1 for i in every if i.get("status") == "done")
            full = every and n == len(every)
            self.app.group_title(rtl(("✓  " if full else "") + (p["name"] if p else "بدون مرحلة")),
                                 u.GREEN if full else u.ACCENT, rtl(f"{n} من {len(every)}") if every else "فاضية",
                                 ("⋯", lambda p=p: self.phase_menu(p)) if p else None)
            for it in sorted(group, key=lambda i: (rank.get(i.get("status"), 1), not i.get("urgent"))):
                self.task_card(it)

    def when(self, iso):
        try:
            d = datetime.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone()
        except (TypeError, ValueError):
            return ""
        return f"{self.ui.day_label(d.strftime('%Y-%m-%d'))} {self.ui.fmt12(d.strftime('%H:%M'))}"

    def task_card(self, it):
        talk, names = self.talk_count(it["id"]), [self.team.name_of(it.get(k)) for k in ("who", "done_by")]
        self.app.rows.add(it["id"], repr((it, talk, names, self.when(it.get("done_at")))), lambda: self.draw_task(it, talk))

    def draw_task(self, it, talk):
        u, c = self.ui, self.app.card()
        status = it.get("status", "todo")
        done, doing = status == "done", status == "doing"
        who = self.team.name_of(it.get("who"))
        if done:
            meta, color = f"خلّصها {self.team.name_of(it.get('done_by'))}  •  {self.when(it.get('done_at'))}", u.GREEN
        elif doing:
            meta, color = f"{who} شغال عليها", u.ACCENT
        else:
            meta, color = (f"على {who}", u.MUTED) if who else ("محد ماسكها", u.URGENT)
        w = c.width - 4
        right = w - 54
        left = 10 + 32 + (0 if done else 58) + (54 if talk else 0)
        title = c.lines(("🔥 " if it.get("urgent") and not done else "") + it.get("title", ""), 15, True, right - left - 8, over=done)
        th, mh = c.height(title, 15, True), c.height("م", 12)
        h = max(62, th + mh + 24)
        mid, top = 5 + h / 2, 5 + (h - th - mh) / 2
        c.text(right, top, title, 15, u.MUTED if done else u.TEXT, True, over=done)
        c.text(right, top + th, rtl(meta), 12, color)
        c.tick(w - 31, mid, done, lambda: self.toggle_done(it))
        x = c.button(10, mid - 15, "⋯", lambda: self.task_menu(it, None), u.MUTED) + 4
        if not done:
            x = c.button(x, mid - 15, "وقّف" if doing else "ابدأ", lambda: self.toggle_doing(it),
                         u.MUTED if doing else u.ACCENT, fill=u.FIELD, w=52) + 2
        if talk:
            c.button(x, mid - 15, f"💬 {talk}", lambda: self.open_chat(it["id"]), u.ACCENT)
        c.back(0, 5, w, 5 + h, 16, u.CARD, u.ACCENT if doing else None, 1 if doing else 0)
        c.done(h + 10)

    # ---------- الشات ----------
    def set_msg_about(self, v):
        self.msg_about = v
        self.paint_composer()

    def paint_composer(self):
        t, u = self.team, self.ui
        if self.msg_about and self.msg_about != "plan" and self.msg_about not in t.items:
            self.msg_about = None
        if self.msg_alert and self.msg_alert != "all" and all(m["id"] != self.msg_alert for m in t.members()):
            self.msg_alert = None
        about = t.about(self.msg_about)
        self.about_btn.configure(text=rtl(f"عن: {short(about, 22)}") + "  ▾" if about else "عن أيش؟  ▾",
                                 text_color=u.ACCENT if about else u.MUTED)
        who = self.msg_alert
        self.alert_btn.configure(text="🔔  " + ("تنبيه" if not who else "نبّه الكل" if who == "all" else f"نبّه {short(t.name_of(who), 12)}"),
                                 text_color=u.URGENT if who else u.MUTED)

    def alert_menu(self):
        m = tk.Menu(self.app.root, tearoff=0)

        def set_(v):
            self.msg_alert = v
            self.paint_composer()
        people = [(x["id"], f"نبّه {x['name']}") for x in self.team.members() if x["id"] != self.team.me]
        for v, label in [("all", "نبّه الكل"), *people, (None, "بدون تنبيه")]:
            m.add_command(label=("✓  " if v == self.msg_alert else "     ") + label, command=lambda v=v: set_(v))
        self.popup(m, self.alert_btn)

    def about_menu(self, current, cmd, none="عام"):
        """قائمة "عن أيش": الخطة والمواضيع والمراحل والرسمات والمهام."""
        m = tk.Menu(self.app.root, tearoff=0)

        def add(menu, id_, name):
            menu.add_command(label=("✓  " if id_ == current else "     ") + short(name, 46), command=lambda: cmd(id_))
        add(m, None, none)
        add(m, "plan", "الخطة كلها")
        m.add_separator()
        for t in self.team.of_kind("topic"):
            add(m, t["id"], t["name"])
        m.add_command(label="＋  موضوع جديد", command=lambda: self.add_topic(cmd))
        m.add_separator()
        tasks = [i for i in self.team.of_kind("task") if i.get("status") != "done"]
        for label, rows in (("مرحلة", self.team.of_kind("phase")), ("رسمة", self.team.of_kind("board")), ("مهمة", tasks)):
            if rows:
                sub = tk.Menu(m, tearoff=0)
                for r in rows:
                    add(sub, r["id"], r.get("title") or r.get("name") or "")
                m.add_cascade(label=label, menu=sub)
        return m

    def add_topic(self, cmd):
        name = self.ask("موضوع جديد", "اسم الموضوع (مثلاً: الشخصيات):")[:60]
        if name:
            old = next((t["id"] for t in self.team.of_kind("topic") if t["name"] == name), None)
            cmd(old or self.team.add("topic", name=name))

    def topic_menu(self, id_):
        t = {**self.team.items.get(id_, {}), "id": id_}

        def drop():
            self.chat_about = self.msg_about = None
            self.delete(t, "الموضوع")
        m = tk.Menu(self.app.root, tearoff=0)
        m.add_command(label="تغيير اسم الموضوع", command=lambda: self.edit(t, "name", "اسم الموضوع"))
        m.add_command(label="حذف الموضوع (رسائله تبقى)", command=drop)
        self.popup(m)

    def talk_count(self, id_):
        with self.team.lock:
            return sum(1 for d in self.team.items.values() if d.get("kind") == "note" and d.get("about") == id_)

    def chat_chips(self):
        un, at = self.team.unread(), self.chat_about
        topic = at if at != "!alert" else None
        self.chip("الكل", at is None, len(un), self.open_chat)
        self.chip("التنبيهات", at == "!alert", sum(1 for n in un if self.team.for_me(n)), lambda: self.open_chat("!alert"))
        self.chip("▾  " + (short(self.team.about(topic), 18) or "موضوع معين"), bool(topic), 0,
                  lambda: self.popup(self.about_menu(topic, self.open_chat, "الكل")))
        if self.team.items.get(topic, {}).get("kind") == "topic":
            self.bar_card.button(self.chip_x, 0, "⋯", lambda: self.topic_menu(topic), self.ui.MUTED, h=32, side="right", back=self.ui.BG)

    def active(self):
        """الشات مفتوح قدامي الحين؟"""
        root = self.app.root
        if self.app.web:
            return bool(self.app.web.state.get("focus") and self.app.web.state.get("chat"))
        try:
            return (self.app.section == "الفريق" and self.view == "الشات" and root.state() != "withdrawn"
                    and root.focus_displayof() is not None)
        except KeyError:  # قائمة منسدلة مفتوحة
            return True

    def focused(self):
        """رجعت للنافذة والشات مفتوح: اللي قدامي صار مقروء."""
        if not self.app.web and self.team.unread() and self.active() and self.team.mark_seen(self.on_screen if self.chat_about else None):
            self.paint_badge()
            if self.active():
                self.paint_chips([])
            self.shown = self.print_of()

    def render_chat(self):
        t, u, rows, cv = self.team, self.ui, self.app.rows, self.canvas()
        # النافذة تاخذ لحظة لين ترتب الصفوف، فنظل نازلين لآخر رسالة ثانية ونص إلا لو حرّك العجلة
        now = time.monotonic()
        stick = self.stick or now < self.down_until or cv.yview()[1] > .98
        if stick:
            self.down_until = now + 1.5
        # نثبّت آخر رسالة قدامه: لو انضاف شي فوقها أو تحتها ما تقفز الشاشة
        from_end = self.app.list.winfo_height() - cv.canvasy(0)
        self.stick, extra, count = False, self.older_asked, len(rows.order)
        self.older_asked = False
        about = self.chat_about
        if about not in (None, "!alert", "plan") and about not in t.items:
            about = self.chat_about = None
        notes = [n for n in t.notes() if not about or (n.get("alert") if about == "!alert" else n.get("about") == about)]
        shown = notes[-self.chat_max:]
        self.on_screen = {n["id"] for n in shown}
        rows.from_end = True

        if not notes:
            self.app.empty("ما فيه تنبيهات" if about == "!alert" else "ما فيه كلام عن هذا للحين" if about else
                           rtl("ابدأوا الكلام من هنا\nاكتب تحت، وحدد رسالتك عن أيش"))
        if len(notes) > len(shown):
            def older():
                c = self.app.card()
                c.button(c.width / 2 - 55, 4, "رسائل أقدم", self.older, u.MUTED, fill=u.FIELD, w=110)
                c.done(42)
            rows.add("older", 1, older)
        new = min((n["at"] for n in t.unread() if n["id"] in self.on_screen), default=None)
        self.new_line = self.new_line or new  # علامة "جديد" تظل مكانها لين تطلع من الشات وترجع
        day, prev = None, None
        for n in shown:
            d = self.when(n.get("at")).rsplit(" ", 2)[0]
            if d != day:
                day, prev = d, None
                self.app.label(f"day {d}", rtl(d), u.MUTED)
            if self.new_line and n.get("at") == self.new_line and n.get("by") != t.me:
                prev = None
                self.app.label("new", rtl("جديد"), u.ACCENT, y=(6, 0))
            same = bool(prev) and not n.get("alert") and not prev.get("alert") and all(prev.get(k) == n.get(k) for k in ("by", "about"))
            wait = n["id"] in t.queue
            rows.add(n["id"], repr((n, same, wait, n.get("about") == about, t.about(n.get("about")), t.name_of(n.get("by")), t.name_of(n.get("alert")))),
                     lambda n=n, same=same, wait=wait: self.bubble(n, same, wait))
            prev = n
        if shown and shown[-1].get("by") == t.me and shown[-1]["id"] not in t.queue:
            who = [m["name"] for m in t.members() if m["id"] != t.me and t.seen_at(m["id"]) >= shown[-1]["at"]]
            if who:
                self.app.label("seen", rtl("شافها: " + "، ".join(who)), u.MUTED, 11, False, (2, 2), "left")

        def scroll():
            self.scroll_job = None
            if self.app.section != "الفريق" or self.view != "الشات":
                return
            if stick:
                if time.monotonic() < self.down_until:
                    cv.yview_moveto(1)
            elif extra or not count:
                cv.yview_moveto(max(0, self.app.list.winfo_reqheight() - from_end) / max(self.app.list.winfo_reqheight(), 1))
        started = time.monotonic()

        def place():
            if time.monotonic() - started > 3:  # الشاشة استقرت، وأي تمرير بعدها منه هو
                return
            if stick and self.down_until:
                self.down_until = time.monotonic() + 1.5
            # بعد ما تاخذ الصفوف أماكنها، ومرة وحدة لو جت دفعات ورا بعض
            if self.scroll_job:
                self.app.root.after_cancel(self.scroll_job)
            self.scroll_job = self.app.root.after(15, scroll)
        rows.on_place = place
        self.app.root.after(10, self.focused)

    def older(self):
        self.chat_max += CHAT_PAGE
        self.older_asked = True
        self.app.refresh()

    def bubble(self, n, same, wait):
        t, u = self.team, self.ui
        mine, alert = n.get("by") == t.me, n.get("alert")
        fill = "#1d4540" if mine else u.CARD
        about = None if same or n.get("about") == self.chat_about else n.get("about")
        c = self.app.card()
        body, source = [n["text"]] if n.get("text") else [], t.items.get(n.get("reply") or "")
        if n.get("photos"):
            body.insert(0, "📷 صورة (تنفتح من الجوال أو الموقع)")
        if n.get("reply"):
            body.insert(0, f"↩ {t.name_of(source.get('by'))}: {short(' '.join(t.preview(source).split()), 60)}" if source else "↩ رسالة انحذفت")
        text = c.lines("\n".join(body), 14, False, min(400, c.width * .74))
        clock = " ".join(self.when(n.get("at")).rsplit(" ", 2)[1:])
        foot = rtl(clock + ("  •  معدّلة" if n.get("edited") else "") + ("  •  تنرسل..." if wait else ""))
        head = "" if same or mine else rtl(t.name_of(n.get("by")))
        tag = rtl(short(t.about(about), 30)) if about else ""
        bell = "" if not alert else rtl("🔔 تنبيه " + (
            "للكل" if alert == "all" else "لك" if alert == t.me else f"لـ {t.name_of(alert)}"))
        # العرض على قد أطول سطر
        tag_w = c.measure(tag, 11, True) + 16 if tag else 0
        w = 28 + max(c.measure(text, 14), c.measure(foot, 11) + 46, c.measure(bell, 12, True) if bell else 0,
                     (c.measure(head, 13, True) + 8 if head else 0) + tag_w)
        gap = 2 if same else 8
        x0 = 0 if mine else c.width - 4 - w
        x, y = x0 + w - 14, gap + 8
        if bell:
            c.text(x, y, bell, 12, u.URGENT, True)
            y += 22
        if head or tag:
            if head:
                i = next((k for k, m in enumerate(t.members()) if m["id"] == n.get("by")), 0)
                c.text(x, y, head, 13, u.PROJECT_COLORS[i % len(u.PROJECT_COLORS)], True)
            if tag:
                c.button(x - (c.measure(head, 13, True) + 8 if head else 0), y - 1, tag, lambda: self.open_chat(about), u.TEXT,
                         size=11, bold=True, fill=u.FIELD_HOVER if mine else u.FIELD, h=21, side="right")
            y += 23
        c.text(x, y, text, 14, u.TEXT)
        y += c.height(text, 14) + 3
        c.text(x, y, foot, 11, u.MUTED)
        c.button(x0 + 6, y - 3, "⋯", lambda: self.popup(self.note_menu(n)), u.MUTED, w=26, h=20, back=fill)
        y += 22
        c.back(x0, gap, x0 + w, y, 16, fill, u.URGENT if alert else None, 1 if alert else 0)
        for key in ("<Button-3>", "<Button-2>") if u.IS_MAC else ("<Button-3>",):
            c.bind(key, lambda e: self.popup(self.note_menu(n)))
        c.done(y)

    def note_menu(self, n):
        m = tk.Menu(self.app.root, tearoff=0)
        text = n.get("text", "")
        m.add_command(label="نسخ", command=lambda: self.copy(text))
        for url in re.findall(r"https?://[^\s<>\"]+", text)[:3]:
            m.add_command(label=f"افتح {short(url, 40)}", command=lambda url=url: webbrowser.open(url))
        m.add_command(label="حوّلها مهمة", command=lambda: self.note_to_task(n))
        if n.get("by") == self.team.me:
            m.add_separator()
            m.add_command(label="تعديل", command=lambda: self.edit(n, "text", "تعديل الرسالة"))
            m.add_command(label="غيّر عن أيش", command=lambda: self.popup(
                self.about_menu(n.get("about"), lambda v: self.change(n, about=v))))
            m.add_command(label="حذف", command=lambda: self.delete(n, "الرسالة"))
        return m

    def note_to_task(self, n):
        def done(title):
            title = " ".join(title.split())[:MAX_TITLE]
            if not title:
                return
            phase = n.get("about") if self.team.items.get(n.get("about"), {}).get("kind") == "phase" else None
            order = max((i.get("order", 0) for i in self.team.of_kind("task")), default=0) + 1
            self.team.add("task", title=title, status="todo", phase=phase, who=None, urgent=False, order=order)
            self.show_view("الخطة")
        self.write("مهمة من الرسالة", n.get("text", "").split("\n")[0], done)

    # ---------- إشعارات الكمبيوتر ----------
    def settings_item(self):
        return next((i for i in self.app.items if self.ui.kind(i) == "settings"), None)

    def push_mode(self):
        return (self.settings_item() or {}).get("team_push", "all")

    def set_push_mode(self, mode):
        """نفس الإعداد اللي في الجوال، ويتزامن معه."""
        it = self.settings_item()
        if it is None:
            it = {"id": f"settings-{self.team.me}", "kind": "settings", "warn": list(self.ui.WARN_BEFORE), "end_alert": True}
            self.app.items.append(it)
        it["team_push"] = mode
        self.ui.save(self.app.items)

    def news(self):
        """تنادى بعد كل تحديث: الرسمات المفتوحة، والعدد الأحمر، وإشعار لو فيه جديد."""
        for w in list(self.boards.values()):
            w.refresh() if w.id in self.team.items else w.close()
        self.paint_badge()
        fresh, mode, active = self.team.take_fresh(), self.push_mode(), self.active()
        fresh = [f for f in fresh if mode != "off" and (f["loud"] or mode == "all") and not (active and f["type"] in ("note", "working"))]
        if fresh:
            self.toast_items += fresh
            if not self.toast_job:  # اللي يجي ورا بعض ينجمع في إشعار واحد
                self.toast_job = self.app.root.after(400, self.show_toast)

    def show_toast(self):
        self.toast_job = None
        if self.toast_items:
            if self.toast:
                self.toast.win.destroy()
            self.toast = TeamToast(self, self.toast_items)

    def toast_closed(self, opened):
        items, self.toast, self.toast_items = self.toast_items, None, []
        if opened:
            chat = any(i["type"] in ("note", "working") for i in items)
            self.app.show("chat" if chat else "plan")
            if self.app.web:
                return
            self.app.switch_section("الفريق")
            if chat:
                self.open_chat()
            else:
                self.show_view("الخطة")

    def paint_badge(self):
        n = len(self.team.unread()) if self.app.cloud.logged_in else 0
        if n:
            here = self.app.section == "الفريق"
            self.badge.configure(text=f" {min(n, 99)} ", bg_color=self.ui.ACCENT if here else self.ui.CARD)
            self.badge.place(relx=.03, rely=.5, anchor="w")
        else:
            self.badge.place_forget()

    # ---------- الرسم ----------
    new_id = staticmethod(new_id)

    def strokes(self, board_id):
        return [s for s in self.team.of_kind("stroke") if s.get("board") == board_id and s.get("pts")]

    def render_boards(self):
        u, boards = self.ui, self.team.of_kind("board")
        if not boards:
            self.app.empty(rtl("ارسموا الخطة مع بعض: مربعات وأسهم وكلام\nاضغط «رسمة جديدة»"))
        for i in range(0, len(boards), 2):
            pair = [(b, self.strokes(b["id"]), self.talk_count(b["id"])) for b in boards[i:i + 2]]
            self.app.rows.add(f"boards {i}", repr(pair), lambda pair=pair: [self.board_card(*x) for x in pair])

    def board_card(self, b, strokes, talk):
        u = self.ui
        c = ctk.CTkFrame(self.app.box, corner_radius=16, fg_color=u.CARD)
        c.pack(side="right", padx=(8, 4), pady=6)
        k = cards.scale_of(self.app.root)
        W, H = round(196 * k), round(116 * k)
        cv = tk.Canvas(c, width=W, height=H, bg=u.CARD, highlightthickness=0, cursor="hand2")
        cv.pack(padx=12, pady=(12, 4))
        view = self.painter.fit(strokes, W, H, 8 * k)
        for s in strokes:
            self.painter.draw(cv, s, view, u.CARD)
        foot = ctk.CTkFrame(c, fg_color="transparent")
        foot.pack(fill="x", padx=12, pady=(0, 10))
        name = ctk.CTkLabel(foot, text=rtl(short(b.get("name", ""), 20)), font=u.font(14, "bold"), text_color=u.TEXT, cursor="hand2")
        name.pack(side="right")
        self.button(foot, "⋯", lambda: self.board_menu(b), width=28, height=26, corner_radius=13,
                    fg_color="transparent", text_color=u.MUTED).pack(side="left")
        if talk:
            self.button(foot, f"💬 {talk}", lambda: self.open_chat(b["id"]), width=40, height=26, corner_radius=13,
                        fg_color="transparent", text_color=u.ACCENT).pack(side="left")
        for w in (cv, name):
            w.bind("<Button-1>", lambda e: self.open_board(b["id"]))

    def open_board(self, id_):
        if id_ in self.boards:
            self.boards[id_].raise_()
        else:
            self.boards[id_] = board.BoardWindow(self, id_)

    def add_board(self):
        name = self.ask("رسمة جديدة", "اسم الرسمة (مثلاً: خريطة الهوب):")[:60]
        if name:
            order = max((b.get("order", 0) for b in self.team.of_kind("board")), default=0) + 1
            id_ = self.team.add("board", name=name, order=order)
            self.app.refresh()
            self.open_board(id_)

    def board_menu(self, b):
        def drop():
            if messagebox.askyesno("حذف الرسمة", f"بتنحذف عند الفريق كله:\n{b.get('name')}", parent=self.app.root):
                self.team.remove(b["id"], *[s["id"] for s in self.strokes(b["id"])])
                self.app.refresh()
        m = tk.Menu(self.app.root, tearoff=0)
        m.add_command(label="💬 الكلام عنها", command=lambda: self.open_chat(b["id"]))
        m.add_command(label="تغيير الاسم", command=lambda: self.edit(b, "name", "اسم الرسمة"))
        m.add_separator()
        m.add_command(label="حذف", command=drop)
        self.popup(m)

    # ---------- أوامر ----------
    def add_tasks(self):
        titles = lines_of(self.title.get())
        if not titles:
            self.title.focus()
            return
        base = max((i.get("order", 0) for i in self.team.of_kind("task")), default=0)
        for n, title in enumerate(titles, 1):
            self.team.add("task", title=title, status="todo", phase=self.new_phase, who=self.new_who,
                          urgent=False, order=base + n)
        self.title.delete(0, "end")
        self.app.refresh()

    def send(self):
        text = self.note.get("1.0", "end").strip()[:MAX_NOTE]
        if not text:
            self.note.focus()
            return
        self.note.delete("1.0", "end")
        about, alert = self.msg_about, self.msg_alert
        self.msg_alert, self.stick, self.new_line = None, True, None
        if self.chat_about != about:
            self.chat_about = None  # عشان تشوف رسالتك
        self.msg_about = self.chat_about  # الرسالة الجاية ما تنحسب على نفس الموضوع بالغلط
        self.team.add("note", text=text, about=about, alert=alert, order=round(time.time() * 1000))
        self.app.refresh()

    def change(self, it, **patch):
        self.team.change(it["id"], patch)
        self.app.refresh()

    def toggle_done(self, it):
        if it.get("status") == "done":
            self.change(it, status="todo", done_by=None, done_at=None)
        else:
            self.change(it, status="done", done_by=self.team.me, done_at=now_iso())

    def toggle_doing(self, it):
        if it.get("status") == "doing":
            self.change(it, status="todo")
            return
        other = it.get("who")
        if other and other != self.team.me and not messagebox.askyesno(
                "المهمة على غيرك", f"هذي على {self.team.name_of(other)}. تاخذها أنت؟", parent=self.app.root):
            return
        self.change(it, status="doing", who=self.team.me)

    def delete(self, it, what):
        name = it.get("title") or it.get("name") or it.get("text", "")
        if messagebox.askyesno(f"حذف {what}", f"بتنحذف عند الفريق كله:\n{short(name, 80)}", parent=self.app.root):
            self.team.remove(it["id"])
            self.app.refresh()

    def edit(self, it, field, title):
        def done(text):
            if field != "text":
                text = " ".join(text.split())[:MAX_TITLE]
            if text and text != it.get(field):
                self.change(it, **{field: text[:MAX_NOTE]}, **({"edited": True} if it.get("kind") == "note" else {}))
        self.write(title, it.get(field, ""), done)

    def write(self, title, value, done, parent=None):
        """نافذة صغيرة تكتب فيها."""
        u, parent = self.ui, parent or self.app.root
        w = ctk.CTkToplevel(parent, fg_color=u.BG)
        w.title(title)
        w.geometry(f"420x250+{parent.winfo_rootx() + 60}+{parent.winfo_rooty() + 120}")
        w.transient(parent)
        box = ctk.CTkTextbox(w, height=150, corner_radius=12, fg_color=u.FIELD, font=u.font(14),
                             text_color=u.TEXT, wrap="word")
        box.pack(fill="both", expand=True, padx=20, pady=(20, 10))
        box._textbox.tag_configure("rtl", justify="right")
        box.insert("1.0", value, "rtl")
        box.bind("<KeyRelease>", lambda e: box._textbox.tag_add("rtl", "1.0", "end"))

        def ok():
            text = box.get("1.0", "end").strip()
            w.destroy()
            done(text)

        self.button(w, "حفظ", ok, main=True, height=40).pack(fill="x", padx=20, pady=(0, 20))
        w.after(150, lambda: (w.lift(), w.focus_force(), box.focus()))
        self.edit_win = w

    def ask(self, title, text):
        u = self.ui
        d = ctk.CTkInputDialog(title=title, text=text, font=u.font(13), fg_color=u.BG, button_fg_color=u.ACCENT,
                               button_hover_color=u.ACCENT_HOVER, entry_fg_color=u.FIELD,
                               entry_border_color=u.FIELD_HOVER, entry_text_color=u.TEXT)
        return (d.get_input() or "").strip()[:80]

    def add_phase(self):
        name = self.ask("مرحلة جديدة", "اسم المرحلة (مثلاً: فيز البوابات):")
        if name:
            order = max((p.get("order", 0) for p in self.team.of_kind("phase")), default=0) + 1
            self.new_phase = self.team.add("phase", name=name, order=order)
            self.app.refresh()

    # ---------- قوائم ----------
    def popup(self, menu, widget=None):
        x, y = ((widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height()) if widget
                else self.app.root.winfo_pointerxy())
        menu.tk_popup(x, y)

    def who_menu(self, parent, current, cmd):
        m = tk.Menu(parent, tearoff=0)
        for uid, name in [(x["id"], x["name"]) for x in self.team.members()] + [(None, "بدون مسؤول")]:
            m.add_command(label=("✓  " if uid == current else "     ") + name, command=lambda u=uid: cmd(u))
        return m

    def phases_menu(self, parent, current, cmd):
        m = tk.Menu(parent, tearoff=0)
        for pid, name in [(p["id"], p["name"]) for p in self.team.of_kind("phase")] + [(None, "بدون مرحلة")]:
            m.add_command(label=("✓  " if pid == current else "     ") + name, command=lambda p=pid: cmd(p))
        return m

    def pick_menu(self, btn, what):
        def set_(v):
            setattr(self, "new_" + what, v)
            self.paint_form()
        make = self.who_menu if what == "who" else self.phases_menu
        self.popup(make(self.app.root, getattr(self, "new_" + what), set_), btn)

    def task_menu(self, it, btn):
        m = tk.Menu(self.app.root, tearoff=0)
        m.add_command(label="💬 الكلام عنها", command=lambda: self.open_chat(it["id"]))
        m.add_cascade(label="المسؤول", menu=self.who_menu(m, it.get("who"), lambda v: self.change(it, who=v)))
        m.add_cascade(label="المرحلة", menu=self.phases_menu(m, it.get("phase"), lambda v: self.change(it, phase=v)))
        m.add_command(label="شيل المستعجلة" if it.get("urgent") else "🔥 مستعجلة",
                      command=lambda: self.change(it, urgent=not it.get("urgent")))
        m.add_command(label="تعديل", command=lambda: self.edit(it, "title", "تعديل المهمة"))
        m.add_separator()
        m.add_command(label="حذف", command=lambda: self.delete(it, "المهمة"))
        self.popup(m, btn)

    def move_phase(self, p, step):
        ps = self.team.of_kind("phase")
        i = next((n for n, x in enumerate(ps) if x["id"] == p["id"]), None)
        if i is None or not 0 <= i + step < len(ps):
            return
        ps[i], ps[i + step] = ps[i + step], ps[i]
        for n, x in enumerate(ps, 1):
            if x.get("order") != n:
                self.team.change(x["id"], {"order": n})
        self.app.refresh()

    def phase_menu(self, p):
        m = tk.Menu(self.app.root, tearoff=0)
        m.add_command(label="💬 الكلام عنها", command=lambda: self.open_chat(p["id"]))
        m.add_command(label="تغيير الاسم", command=lambda: self.edit(p, "name", "اسم المرحلة"))
        m.add_command(label="فوق", command=lambda: self.move_phase(p, -1))
        m.add_command(label="تحت", command=lambda: self.move_phase(p, 1))
        m.add_separator()
        m.add_command(label="حذف المرحلة (مهامها تبقى)", command=lambda: self.delete(p, "المرحلة"))
        self.popup(m)

    def code(self):
        c = self.team.team["code"]
        return "-".join(c[i:i + 4] for i in range(0, len(c), 4))

    def team_menu(self):
        t = self.team
        m = tk.Menu(self.app.root, tearoff=0)
        on = [m_["name"] + (f": {short(w['text'], 24)}" if w.get("text") else "") for m_ in t.members() if (w := t.working(m_["id"]))]
        if on:
            m.add_command(label="شغالين الآن: " + "، ".join(on), state="disabled")
        if t.working(t.me):
            m.add_command(label="وقّفت شغل", command=lambda: t.set_working(False))
        else:
            m.add_command(label="أنا شغال الآن (يوصل إشعار للباقين)", command=lambda: t.set_working(True))
        m.add_separator()
        code = self.code()
        m.add_command(label=f"نسخ كود الدخول:  {code}", command=lambda: self.copy(code))
        sub = tk.Menu(m, tearoff=0)
        for v, label in PUSH_MODES:
            sub.add_command(label=("✓  " if v == self.push_mode() else "     ") + label, command=lambda v=v: self.set_push_mode(v))
        m.add_cascade(label="إشعارات الفريق", menu=sub)
        m.add_separator()
        owner = t.team["owner"]
        for x in t.members():
            label = x["name"] + ("  (صاحب الفريق)" if x["id"] == owner else "")
            if t.me == owner and x["id"] != owner:
                sub = tk.Menu(m, tearoff=0)
                sub.add_command(label="طلّعه من الفريق", command=lambda x=x: self.kick(
                    x["id"], f"بيطلع {x['name']} وما يشوف الخطة. مهامه تبقى، والكود بيتغيّر."))
                m.add_cascade(label=label, menu=sub)
            else:
                m.add_command(label=label, state="disabled")
        m.add_separator()
        alone = t.me == owner and len(t.members()) == 1
        if alone or t.me != owner:
            m.add_command(label="حذف الفريق" if alone else "الخروج من الفريق", command=lambda: self.kick(
                t.me, "بينحذف الفريق وخطته وملاحظاته نهائيًا." if alone else "بتطلع من الفريق وما تشوف الخطة."))
        self.popup(m)

    def copy(self, text):
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(text)

    def kick(self, uid, msg):
        if not messagebox.askyesno("متأكد؟", msg, parent=self.app.root):
            return

        def done(err):
            if err:
                messagebox.showerror("ما زبطت", net_text(err), parent=self.app.root)
            self.app.refresh()
        self.app.background(lambda: self.team.kick(uid), done)


class TeamToast:
    """إشعار من الفريق ينزل من فوق الشاشة، بنفس شكل إشعار التذكير."""

    W, H = 480, 142
    STAY = 9000  # العادي يختفي لحاله، والتنبيه يظل لين تسكره

    def __init__(self, view, items):
        u, last, loud = view.ui, items[-1], [i for i in items if i["loud"]]
        self.view = view
        if loud:
            last = loud[-1]
        who = short(view.team.name_of(last.get("by")) or "الفريق", 16)
        head = {"assigned": f"📌  {who} حط عليك مهمة", "done": f"✅  {who} خلّص مهمة", "working": f"🟢  {who} شغال الآن"}.get(
            last["type"], f"↩️  {who} رد عليك" if last.get("reply") else ("🔔  تنبيه من " if last["loud"] else "💬  ") + who)
        if last.get("about"):
            head += f"  •  {short(last['about'], 22)}"
        color = u.URGENT if loud else u.ACCENT
        w = self.win = tk.Toplevel(view.app.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        u.make_transparent(w)
        self.x = (w.winfo_screenwidth() - self.W) // 2
        self.target = (40 if u.IS_MAC else 18) + len(view.app.toasts) * (self.H + 12)
        self.y = -self.H
        w.geometry(f"{self.W}x{self.H}+{self.x}+{self.y}")
        outer = ctk.CTkFrame(w, corner_radius=22, fg_color=u.CARD, border_width=2, border_color=color, bg_color=u.KEY)
        outer.pack(fill="both", expand=True)
        top = ctk.CTkFrame(outer, fg_color="transparent")
        top.pack(fill="x", padx=20, pady=(14, 0))
        ctk.CTkLabel(top, text=rtl(head), text_color=color, font=u.font(12, "bold")).pack(side="right")
        if len(items) > 1:
            ctk.CTkLabel(top, text=rtl(f"ومعها {len(items) - 1}"), text_color=u.MUTED, font=u.font(12)).pack(side="left")
        f = u.font(15, "bold")
        lines = rtl(" ".join(last["text"].split()), f, self.W - 70).split("\n")
        if len(lines) > 2:
            lines = [lines[0], lines[1][:-1] + "…" + lines[1][-1]]
        ctk.CTkLabel(outer, text="\n".join(lines), text_color=u.TEXT, font=f, justify="right", anchor="e").pack(
            fill="x", padx=20, pady=(2, 4))
        btns = ctk.CTkFrame(outer, fg_color="transparent")
        btns.pack(side="bottom", fill="x", padx=20, pady=(0, 14))
        view.button(btns, "افتح", lambda: self.close(True), main=True, width=90, height=34).pack(side="right")
        view.button(btns, "حسناً", lambda: self.close(False), width=80, height=34).pack(side="right", padx=8)
        u.beep()
        self.slide()
        if not loud:
            w.after(self.STAY, lambda: self.close(False))

    def slide(self):
        if self.y < self.target:
            self.y = min(self.target, self.y + 16)
            self.win.geometry(f"+{self.x}+{self.y}")
            self.win.after(10, self.slide)

    def close(self, opened):
        self.win.destroy()
        self.view.toast_closed(opened)


def rtl(text, font=None, width=None):
    """tkinter يلخبط ترتيب السطر لو فيه عربي وإنجليزي، فنقسم الأسطر بأنفسنا ونعلّم كل سطر إنه من اليمين."""
    out = []
    for para in text.split("\n"):
        line = ""
        for word in para.split(" "):
            while width and font.measure(word) > width:  # رابط طويل ما فيه مسافات
                cut = next(n for n in range(len(word) - 1, 0, -1) if n == 1 or font.measure(word[:n]) <= width)
                out += [line, word[:cut]] if line else [word[:cut]]
                line, word = "", word[cut:]
            if width and line and font.measure(f"{line} {word}") > width:
                out.append(line)
                line = word
            else:
                line = f"{line} {word}" if line else word
        out.append(line)
    return "\n".join(f"\u202b{x}\u202c" for x in out)


def short(text, n=16):
    text = text or ""
    return text if len(text) <= n else text[:n - 1] + "…"
