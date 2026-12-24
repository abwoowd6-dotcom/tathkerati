"""قسم الفريق: خطة ومهام وملاحظات مشتركة بين أعضاء الفريق.

منفصل تمامًا عن التذكيرات الخاصة: له جداول ثانية في السيرفر وملف ثاني هنا (team.json).
"""
import copy
import json
import os
import threading
import time
import tkinter as tk
import uuid
from datetime import datetime, timedelta, timezone
from tkinter import messagebox
from urllib.parse import quote

import customtkinter as ctk

import cloud

TEAM_EVERY = 20  # ثواني بين كل تحديث لأسماء الأعضاء
MAX_TITLE, MAX_NOTE = 300, 4000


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


class Team:
    """البيانات والمزامنة. نفس فكرة cloud.py: نسخة على الجهاز وطابور للي ما انرفع."""

    def __init__(self, cl, app_dir):
        self.cloud = cl
        self.file = os.path.join(app_dir, "team.json")
        self.lock = threading.RLock()
        self.on_change = None
        self._checked = 0.0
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
            rows = [{**copy.deepcopy(d), "id": k} for k, d in self.items.items() if d.get("kind") == kind]
        return sorted(rows, key=lambda i: (i.get("order", 0), i.get("at", ""), i["id"]))

    # ---------- تعديل ----------
    def change(self, id_, patch):
        with self.lock:
            self.items.setdefault(id_, {}).update(patch)
            q = self.queue.setdefault(id_, {"data": {}, "deleted": False})
            q["data"].update(patch)
            self._save()
        self.cloud._wake.set()

    def add(self, kind, **data):
        id_ = new_id()
        self.change(id_, {"kind": kind, "by": self.me, "at": now_iso(), **data})
        return id_

    def remove(self, id_):
        with self.lock:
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
                self._push()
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
            return
        self._rpc("team_save", p_team=tid, p_items=[{"id": k, **v} for k, v in batch.items()])
        with self.lock:
            for k, v in batch.items():
                if self.queue.get(k) == v:
                    del self.queue[k]
            self._save()

    def _pull(self):
        with self.lock:
            tid, since = self.team["id"], self.since
        q = f"team_id=eq.{tid}&select=id,data,deleted,updated_at&order=updated_at.asc"
        if since:
            # نرجع نص دقيقة: لو اثنين حفظوا بنفس اللحظة ما يفوتنا واحد منهم
            t = datetime.strptime(since[:19], "%Y-%m-%dT%H:%M:%S") - timedelta(seconds=30)
            q += "&updated_at=gte." + quote(t.strftime("%Y-%m-%dT%H:%M:%SZ"))
        rows = cloud._request("GET", "/rest/v1/team_items?" + q, token=self.cloud._token()) or []
        with self.lock:
            if not rows or not self.team or self.team["id"] != tid:
                return False
            before = copy.deepcopy(self.items)
            for r in rows:
                mine = self.queue.get(r["id"])
                if r["deleted"] or (mine and mine["deleted"]):
                    self.items.pop(r["id"], None)
                else:
                    self.items[r["id"]] = {**r["data"], **(mine["data"] if mine else {})}
            self.since = rows[-1]["updated_at"]
            self._save()
            return self.items != before


class TeamView:
    """واجهة القسم داخل نافذة البرنامج. ui = ملف البرنامج الرئيسي (الألوان والخطوط)."""

    def __init__(self, app, team, ui):
        self.app, self.team, self.ui = app, team, ui
        self.view = "الخطة"
        self.who = None          # تصفية بعضو (None = الكل)
        self.new_phase = None
        self.new_who = None
        self.build()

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

        self.note_form = ctk.CTkFrame(self.form, corner_radius=18, fg_color=u.CARD)
        self.note = ctk.CTkTextbox(self.note_form, height=84, corner_radius=12, fg_color=u.FIELD,
                                   font=u.font(14), text_color=u.TEXT, wrap="word")
        self.note.pack(fill="x", padx=16, pady=(16, 10))
        self.note._textbox.tag_configure("rtl", justify="right")
        self.note.bind("<KeyRelease>", lambda e: self.note._textbox.tag_add("rtl", "1.0", "end"))
        self.button(self.note_form, "＋  إضافة ملاحظة", self.add_note, main=True, height=40).pack(
            anchor="e", padx=16, pady=(0, 16))

        self.bar = ctk.CTkFrame(a.sub_holder, fg_color="transparent")
        self.tabs = a.seg(self.bar, ["الملاحظات", "الخطة"], self.show_view, height=34)
        self.tabs.set("الخطة")
        self.tabs.pack(fill="x")
        self.chips = ctk.CTkFrame(self.bar, fg_color="transparent", height=36)
        self.chips.pack(fill="x", pady=(10, 0))

    def pack(self):
        for g in self.gaps:
            g.pack_forget()
        self.form.pack(fill="x")
        self.bar.pack(fill="x", pady=(12, 0))

    def pack_forget(self):
        self.form.pack_forget()
        self.bar.pack_forget()
        for g in self.gaps:
            g.pack_forget()

    def show_view(self, view):
        self.view = view
        self.app.refresh()

    def focus(self):
        (self.title if self.view == "الخطة" else self.note).focus()

    # ---------- رسم ----------
    def render(self):
        t, u = self.team, self.ui
        ready = self.app.cloud.logged_in and t.state == "ok"
        if not ready:
            self.pack_forget()
            for g in self.gaps:
                g.pack()
        elif not self.form.winfo_manager():
            self.pack()
        tasks = t.of_kind("task")
        done = sum(1 for i in tasks if i.get("status") == "done")
        self.app.prog_title.configure(text=t.team["name"] if ready else "الفريق")
        self.app.prog_count.configure(text=f"خلّصتوا {done} من {len(tasks)}" if ready and tasks else "")
        self.app.bar.set(done / len(tasks) if ready and tasks else 0)
        if not self.app.cloud.logged_in:
            self.app.empty("سجّل دخول أول عشان تفتح قسم الفريق")
            self.button(self.app.list, "تسجيل الدخول", self.app.open_login, main=True).pack()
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
                self.button(self.app.list, "انسخ كود الدخول وأرسله لأصحابك", lambda: self.copy(self.code()),
                            text_color=u.ACCENT).pack(fill="x", pady=(4, 6), padx=(0, 4))
            if self.view == "الخطة":
                self.render_plan(tasks)
            else:
                self.render_notes()

    def render_join(self):
        u, box = self.ui, self.app.list
        self.app.editing = True  # عشان التحديث التلقائي ما يمسح اللي تكتبه
        field = dict(height=42, corner_radius=12, fg_color=u.FIELD, border_width=0, justify="right",
                     font=u.font(14), text_color=u.TEXT)

        def card(title, sub, hints, label, action):
            c = ctk.CTkFrame(box, corner_radius=16, fg_color=u.CARD)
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
                try:
                    action(*vals)
                except cloud.AuthError as err:
                    msg.configure(text=error_text(err))
                    return
                except OSError:
                    msg.configure(text="ما قدرت أتصل، تأكد من النت")
                    return
                self.app.refresh()

            es[-1].bind("<Return>", go)
            self.button(c, label, go, main=True, height=40).pack(fill="x", padx=18, pady=(12, 0))
            msg.pack(fill="x", padx=18, pady=(4, 8))

        card("عندي كود", "خذ الكود من صاحبك اللي سوا الفريق", ["الكود", "اسمك"], "دخول الفريق", self.team.join)
        card("فريق جديد", "تسويه أنت وترسل الكود لأصحابك", ["اسم الفريق", "اسمك"], "سوّ الفريق", self.team.create)

    def paint_form(self):
        show, hide = ((self.task_form, self.note_form) if self.view == "الخطة" else (self.note_form, self.task_form))
        hide.pack_forget()
        if not show.winfo_manager():  # ما نعيد رسمها وأنت تكتب فيها
            show.pack(fill="x")
        phases = {p["id"]: p["name"] for p in self.team.of_kind("phase")}
        if self.new_phase not in phases:
            self.new_phase = None
        self.phase_btn.configure(text="▾  " + short(phases.get(self.new_phase, "بدون مرحلة")))
        self.who_btn.configure(text="▾  " + (short(self.team.name_of(self.new_who)) or "بدون مسؤول"))

    def paint_chips(self, tasks):
        u = self.ui
        for c in self.chips.winfo_children():
            c.destroy()
        if self.view == "الخطة":
            left = {}
            for i in tasks:
                if i.get("status") != "done":
                    left[i.get("who")] = left.get(i.get("who"), 0) + 1

            def chip(text, uid, n):
                on = self.who == uid
                self.button(self.chips, f"{text}  {n}" if n else text, lambda: self.pick_who(uid), height=32,
                            corner_radius=16, fg_color=u.ACCENT if on else u.FIELD,
                            text_color="#0d0e13" if on else u.TEXT).pack(side="right", padx=(0, 6))

            chip("الكل", None, sum(left.values()))
            for m in self.team.members():
                chip("لي" if m["id"] == self.team.me else short(m["name"], 10), m["id"], left.get(m["id"], 0))
        self.team_btn = self.button(self.chips, "👥", self.team_menu, height=32, corner_radius=16,
                                    fg_color="transparent", text_color=u.MUTED)
        self.team_btn.pack(side="left")
        if self.view == "الخطة":
            self.button(self.chips, "＋  مرحلة", self.add_phase, height=32, corner_radius=16, text_color=u.MUTED,
                        fg_color="transparent", border_width=1, border_color=u.FIELD_HOVER).pack(side="left", padx=6)

    def pick_who(self, uid):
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
        u = self.ui
        status = it.get("status", "todo")
        done, doing = status == "done", status == "doing"
        c = ctk.CTkFrame(self.app.list, corner_radius=16, fg_color=u.CARD, border_width=1 if doing else 0,
                         border_color=u.ACCENT)
        c.pack(fill="x", pady=5, padx=(0, 4))
        ctk.CTkButton(c, text="✓" if done else "", width=30, height=30, corner_radius=15,
                      fg_color=u.GREEN if done else "transparent", hover_color=u.GREEN if done else u.FIELD,
                      border_width=2, border_color=u.GREEN if done else u.MUTED, text_color="#06130d",
                      border_spacing=0, font=u.font(14, "bold"),
                      command=lambda: self.toggle_done(it)).pack(side="right", padx=(8, 16), pady=16)
        left = ctk.CTkFrame(c, fg_color="transparent")
        left.pack(side="left", padx=10)
        more = self.button(left, "⋯", lambda: self.task_menu(it, more), width=30, height=30, corner_radius=15,
                           fg_color="transparent", text_color=u.MUTED)
        more.pack(side="left")
        if not done:
            self.button(left, "وقّف" if doing else "ابدأ", lambda: self.toggle_doing(it), width=52, height=30,
                        corner_radius=15, text_color=u.MUTED if doing else u.ACCENT).pack(side="left", padx=(4, 0))
        mid = ctk.CTkFrame(c, fg_color="transparent")
        mid.pack(side="right", fill="x", expand=True, pady=12)
        f = u.font(15, "bold", overstrike=done)
        ctk.CTkLabel(mid, text=rtl(("🔥 " if it.get("urgent") and not done else "") + it.get("title", ""), f, 230),
                     anchor="e", justify="right", text_color=u.MUTED if done else u.TEXT, font=f).pack(fill="x")
        who = self.team.name_of(it.get("who"))
        if done:
            meta, color = f"خلّصها {self.team.name_of(it.get('done_by'))}  •  {self.when(it.get('done_at'))}", u.GREEN
        elif doing:
            meta, color = f"{who} شغال عليها", u.ACCENT
        else:
            meta, color = (f"على {who}", u.MUTED) if who else ("محد ماسكها", u.URGENT)
        ctk.CTkLabel(mid, text=rtl(meta), anchor="e", font=u.font(12), text_color=color).pack(fill="x")

    def render_notes(self):
        u = self.ui
        notes = sorted(self.team.of_kind("note"), key=lambda n: n.get("at", ""), reverse=True)
        if not notes:
            self.app.empty("ما فيه ملاحظات للحين\nاكتب أول وحدة من فوق")
        for n in notes:
            c = ctk.CTkFrame(self.app.list, corner_radius=16, fg_color=u.CARD)
            c.pack(fill="x", pady=5, padx=(0, 4))
            top = ctk.CTkFrame(c, fg_color="transparent")
            top.pack(fill="x", padx=16, pady=(10, 0))
            ctk.CTkLabel(top, text=self.team.name_of(n.get("by")), font=u.font(13, "bold"),
                         text_color=u.ACCENT).pack(side="right")
            ctk.CTkLabel(top, text=self.when(n.get("at")) + ("  •  معدّلة" if n.get("edited") else ""),
                         font=u.font(11), text_color=u.MUTED).pack(side="right", padx=8)
            if n.get("by") == self.team.me:
                self.button(top, "✕", lambda n=n: self.delete(n, "الملاحظة"), width=28, height=28,
                            fg_color="transparent", text_color=u.MUTED).pack(side="left")
                self.button(top, "تعديل", lambda n=n: self.edit(n, "text", "تعديل الملاحظة"), height=28,
                            fg_color="transparent", text_color=u.MUTED).pack(side="left")
            f = u.font(14)
            ctk.CTkLabel(c, text=rtl(n.get("text", ""), f, 400), anchor="e", justify="right",
                         font=f, text_color=u.TEXT).pack(fill="x", padx=16, pady=(4, 14))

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

    def add_note(self):
        text = self.note.get("1.0", "end").strip()[:MAX_NOTE]
        if not text:
            self.note.focus()
            return
        self.team.add("note", text=text)
        self.note.delete("1.0", "end")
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
        u = self.ui
        w = ctk.CTkToplevel(self.app.root, fg_color=u.BG)
        w.title(title)
        w.geometry("420x250")
        w.transient(self.app.root)
        box = ctk.CTkTextbox(w, height=150, corner_radius=12, fg_color=u.FIELD, font=u.font(14),
                             text_color=u.TEXT, wrap="word")
        box.pack(fill="both", expand=True, padx=20, pady=(20, 10))
        box._textbox.tag_configure("rtl", justify="right")
        box.insert("1.0", it.get(field, ""), "rtl")
        box.bind("<KeyRelease>", lambda e: box._textbox.tag_add("rtl", "1.0", "end"))

        def ok():
            text = box.get("1.0", "end").strip()
            if field != "text":
                text = " ".join(text.split())[:MAX_TITLE]
            if text and text != it.get(field):
                patch = {field: text[:MAX_NOTE]}
                self.change(it, **patch, **({"edited": True} if field == "text" else {}))
            w.destroy()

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
        code = self.code()
        m.add_command(label=f"نسخ كود الدخول:  {code}", command=lambda: self.copy(code))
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
        self.popup(m, self.team_btn)

    def copy(self, text):
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(text)

    def kick(self, uid, msg):
        if not messagebox.askyesno("متأكد؟", msg, parent=self.app.root):
            return
        try:
            self.team.kick(uid)
        except cloud.AuthError as err:
            messagebox.showerror("ما زبطت", error_text(err), parent=self.app.root)
        except OSError:
            messagebox.showerror("ما زبطت", "ما قدرت أتصل، تأكد من النت", parent=self.app.root)
        self.app.refresh()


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
