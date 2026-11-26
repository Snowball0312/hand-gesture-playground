# -*- coding: utf-8 -*-
"""回忆长廊：黑色空间里的 8 张记忆卡片。

- 图片是 4:3 卡片，始终正面朝向镜头；
- 两层环形随机分布，高度错落；
- 右手张手前推/后拉 = 沿视线前进/后退；
- 左手捏合拖动 = 环顾；
- 视线中心对准某张 + 右手捏合 = 选中，图片飞到屏幕中央放大到 60% 屏高；
- 选中后镜头固定、其他图片淡出，再捏合一次退出。
"""
import math
import random
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PyQt6.QtCore import Qt, QPointF, QRectF, QTimer
from PyQt6.QtGui import (QColor, QFont, QImageReader, QLinearGradient,
                         QPainter, QPainterPath, QPen, QPixmap, QRadialGradient)
from PyQt6.QtWidgets import QWidget

from controls import GalleryControls, near_fade, soft_limit

FOV_DEG = 52.0
MAX_RADIUS = 2.55
CARD_ASPECT = 4.0 / 3.0
CARD_WORLD_H = 1.35
MAX_MOVE_SPEED = 3.0
FOCUS_H = 0.60
CANDIDATE_MIN_ALPHA = 0.34  # 淡到看不清的卡片不再参与准星候选


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _smoothstep(t):
    t = _clamp(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


@dataclass
class MemoryCard:
    path: Path
    pixmap: QPixmap
    tint: QColor
    aspect: float
    world_h: float = CARD_WORLD_H
    pos: np.ndarray = field(default_factory=lambda: np.zeros(3))
    rect: QRectF = field(default_factory=QRectF)
    z: float = 0.0

    @property
    def world_w(self):
        return self.world_h * CARD_ASPECT


class GalleryWidget(QWidget):
    def __init__(self, paths, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.BlankCursor)

        self._cards = []
        for p in paths:
            card = self._load_card(Path(p))
            if card is not None:
                self._cards.append(card)
        if not self._cards:
            raise ValueError("没有可用的图片")

        # 相机：站在两层环的中间，只能在一个有限球形空间里漂移
        self.pos = np.zeros(3, dtype=np.float64)
        self.yaw = 0.0
        self.pitch = -0.055
        self.yaw_target = self.yaw
        self.pitch_target = self.pitch
        self.move_speed = 0.0
        self.move_target = 0.0
        self._hand_target = 0.0
        self._key_forward = 0.0

        self._last_t = 0.0
        self._candidate = None
        self._selected = None
        self._focus = None
        self.ctrl = GalleryControls()
        self._pinch_hold = 0.0

        self._hint_until = time.perf_counter() + 8.0
        self._notice = ""
        self._notice_until = 0.0
        self._last_mouse = None

        self._layout_cards()

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def show_notice(self, text, secs=6.0):
        """摄像头/模型不可用时的非阻塞提示。"""
        self._notice = str(text)
        self._notice_until = time.perf_counter() + secs
        self.update()

    # ---------------- loading / layout ----------------
    @staticmethod
    def _load_card(path):
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        img = reader.read()
        if img.isNull():
            return None
        # 预缩到足够屏幕显示的大小，避免每帧从 4K 原图缩放
        if img.width() > 1800 or img.height() > 1350:
            img = img.scaled(1800, 1350,
                             Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        pix = QPixmap.fromImage(img)
        aspect = img.width() / max(1, img.height())
        small = img.scaled(12, 12,
                           Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        # 取平均色做每张卡片的光晕颜色；太黑的图用冷白兜底
        acc = [0, 0, 0, 0]
        for y in range(small.height()):
            for x in range(small.width()):
                c = QColor(small.pixel(x, y))
                acc[0] += c.red(); acc[1] += c.green(); acc[2] += c.blue(); acc[3] += 1
        tint = QColor(acc[0] // max(1, acc[3]),
                      acc[1] // max(1, acc[3]),
                      acc[2] // max(1, acc[3]))
        if tint.red() + tint.green() + tint.blue() < 90:
            tint = QColor(155, 190, 225)
        return MemoryCard(path=path, pixmap=pix, tint=tint, aspect=aspect)

    def _layout_cards(self):
        """两层环 + 随机高度；内圈先放一张正面图，用户一进来就有东西看。"""
        n = len(self._cards)
        inner_n = (n + 1) // 2
        outer_n = n - inner_n
        seed = 20261126 + sum(len(c.path.name) for c in self._cards) * 7919
        rng = random.Random(seed)
        inner_angles = [2.0 * math.pi * i / max(1, inner_n) for i in range(inner_n)]
        # 外圈四张放在前方两侧和后方两侧，进场时左右两边也有内容
        if outer_n == 4:
            outer_angles = [0.46, math.pi - 0.46,
                            math.pi + 0.46, 2.0 * math.pi - 0.46]
        else:
            outer_angles = [2.0 * math.pi * i / max(1, outer_n) + math.pi / max(1, outer_n)
                            for i in range(outer_n)]
        # 第一张内圈放在正前方，避免进场后一张都看不到
        for i in range(len(inner_angles)):
            inner_angles[i] += (0.0 if i == 0 else rng.uniform(-0.16, 0.16))
        for i in range(len(outer_angles)):
            outer_angles[i] += rng.uniform(-0.08, 0.08)

        for i, card in enumerate(self._cards):
            if i < inner_n:
                ang = inner_angles[i]
                rad = 4.15 + rng.uniform(-0.15, 0.25)
                hy = 0.10 if i == 0 else rng.uniform(-1.15, 1.45)
            else:
                j = i - inner_n
                ang = outer_angles[j % max(1, outer_n)]
                rad = 6.25 + rng.uniform(-0.35, 0.45)
                hy = rng.uniform(-2.0, 2.0)
            card.pos = np.array([rad * math.sin(ang), hy,
                                 rad * math.cos(ang)], dtype=np.float64)
            card.rect = QRectF()

    # ---------------- camera / projection ----------------
    def _basis(self):
        cy = math.cos(self.pitch)
        sy = math.sin(self.pitch)
        forward = np.array([cy * math.sin(self.yaw), sy, cy * math.cos(self.yaw)])
        right = np.array([math.cos(self.yaw), 0.0, -math.sin(self.yaw)])
        up = np.cross(forward, right)
        up /= (np.linalg.norm(up) + 1e-9)
        forward /= (np.linalg.norm(forward) + 1e-9)
        return right, up, forward

    def _focal(self):
        h = max(1, self.height())
        return (h / 2.0) / math.tan(math.radians(FOV_DEG) / 2.0)

    def _project_all(self):
        w, h = self.width(), self.height()
        if w < 2 or h < 2:
            return []
        r, u, f = self._basis()
        focal = self._focal()
        visible = []
        for card in self._cards:
            rel = card.pos - self.pos
            xc = float(np.dot(rel, r))
            yc = float(np.dot(rel, u))
            zc = float(np.dot(rel, f))
            card.z = zc
            if zc <= 0.35:
                card.rect = QRectF()
                continue
            hpx = focal * card.world_h / zc
            wpx = hpx * CARD_ASPECT
            sx = w / 2.0 + focal * xc / zc
            sy = h / 2.0 - focal * yc / zc
            card.rect = QRectF(sx - wpx / 2.0, sy - hpx / 2.0, wpx, hpx)
            visible.append(card)
        return visible

    def _update_candidate(self):
        if self._focus is not None:
            self.ctrl.picker.reset()
            self._candidate = self._focus["card"]
            self._selected = self._focus["card"]
            return
        items = [(c, (c.rect.x(), c.rect.y(), c.rect.width(), c.rect.height()), c.z)
                 for c in self._cards
                 if c.rect.width() >= 26 and c.z > 0.55
                 and self._card_alpha(c) >= CANDIDATE_MIN_ALPHA]
        center = (self.width() / 2.0, self.height() / 2.0)
        self._candidate = self.ctrl.picker.update(
            items, center, time.perf_counter(),
            (self.width(), self.height()))

    def _card_alpha(self, card):
        if card.z <= 0.35:
            return 0.0
        # 太远：慢慢淡进视野
        far = _clamp((24.0 - card.z) / 6.0, 0.0, 1.0)
        # 太近：按“卡高占屏高的比例”淡出。离得越近画面占比越大，一张图会把
        # 整个视野糊死，什么都看不见；压暗之后既还能看清这张，也能透过它看到
        # 后面的空间。
        cover = card.rect.height() / max(1.0, float(self.height()))
        return far * near_fade(cover)

    def _soft_step(self, step):
        """沿视线走 step，靠近活动范围边缘时自动减速。"""
        room = MAX_RADIUS - float(np.linalg.norm(self.pos))
        return soft_limit(step, room)

    # ---------------- tick / movement ----------------
    def _tick(self):
        now = time.perf_counter()
        if self._last_t == 0.0:
            dt = 0.016
        else:
            dt = now - self._last_t
        self._last_t = now
        dt = _clamp(dt, 0.001, 0.05)

        if self._focus is not None:
            self._advance_focus(dt)
            self._project_all()
        else:
            # 环顾：目标角度由左手拖动设定，渲染层做指数平滑
            k = 1.0 - math.exp(-dt * 15.0)
            self.yaw += (self.yaw_target - self.yaw) * k
            self.pitch += (self.pitch_target - self.pitch) * k
            self.pitch = _clamp(self.pitch, -1.18, 1.18)

            # 键盘兜底和手势速度分开，摄像头回调清空手势速度时不会把 W/S 也清掉
            self.move_target = self._hand_target + float(self._key_forward) * MAX_MOVE_SPEED
            self.move_speed += ((self.move_target - self.move_speed)
                                * (1.0 - math.exp(-dt * 7.0)))
            if abs(self.move_target) < 0.05 and abs(self.move_speed) < 0.03:
                self.move_speed = 0.0
            if abs(self.move_speed) > 0.01:
                _, _, forward = self._basis()
                want = self.move_speed * dt
                step = self._soft_step(want)
                self.pos += forward * step
                if abs(step) < abs(want) * 0.5:
                    # 贴在软边界上：把残余速度泄掉，松手时不会有一下猛冲
                    self.move_speed *= 0.82
                n = float(np.linalg.norm(self.pos))
                if n > MAX_RADIUS:
                    # 兜底：斜着走时软限位仍可能溢出一点点
                    self.pos = self.pos * (MAX_RADIUS / n)

            self._project_all()
            self._update_candidate()

        self.update()

    def _advance_focus(self, dt):
        f = self._focus
        if f is None:
            return
        dur = 0.62 if f["phase"] == "in" else 0.40
        f["t"] += dt / dur
        if f["t"] >= 1.0:
            f["t"] = 1.0
            if f["phase"] == "out":
                self._focus = None
                self._selected = None
                self._candidate = None
        elif f["phase"] == "in":
            f["done"] = True

    def _focus_rect(self, f):
        t = _smoothstep(f["t"])
        a = f["from"]
        b = f["to"]
        return QRectF(a.x() + (b.x() - a.x()) * t,
                      a.y() + (b.y() - a.y()) * t,
                      a.width() + (b.width() - a.width()) * t,
                      a.height() + (b.height() - a.height()) * t)

    def _begin_focus(self, card):
        if card is None or card.rect.width() < 20:
            return
        h = self.height()
        th = h * FOCUS_H
        tw = th * CARD_ASPECT
        if tw > self.width() * 0.90:
            tw = self.width() * 0.90
            th = tw / CARD_ASPECT
        target = QRectF((self.width() - tw) / 2.0,
                        (self.height() - th) / 2.0, tw, th)
        self._focus = {"card": card, "phase": "in", "t": 0.0,
                       "from": QRectF(card.rect), "to": target,
                       "done": False, "origin": QRectF(card.rect)}
        self._selected = card
        self._candidate = None
        self._hand_target = 0.0
        # 进出选中时手距都会变，基准必须重校，否则一退出就自己往前飞
        self.ctrl.depth.reset()
        self.ctrl.gaze.reset()
        self.ctrl.picker.reset()

    def _request_exit_focus(self):
        if self._focus is None:
            return
        if self._focus["phase"] == "out":
            return
        cur = self._focus_rect(self._focus)
        f = self._focus
        f["phase"] = "out"
        f["t"] = 0.0
        f["from"] = QRectF(cur)
        f["to"] = QRectF(f["origin"])

    # ---------------- hands ----------------
    def on_hands(self, hands, labels=None):
        now = time.perf_counter()
        in_focus = self._focus is not None
        res = self.ctrl.update(hands, labels, now, in_focus)
        self._pinch_hold = res["hold"]

        if res["fired"]:
            if in_focus:
                self._request_exit_focus()
            elif self._candidate is not None:
                self._begin_focus(self._candidate)
            self._hand_target = 0.0
            self.update()
            return

        if in_focus:
            # 选中期间镜头完全冻结，只有“再捏一次”有意义
            self._hand_target = 0.0
            return

        self.yaw_target += res["dyaw"]
        self.pitch_target = _clamp(self.pitch_target - res["dpitch"], -1.18, 1.18)
        self._hand_target = res["move"]

    # ---------------- painting ----------------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(0, 0, 0))
        # 极淡的冷色中心，保持“漆黑”但让空间有纵深
        bg = QRadialGradient(w / 2.0, h * 0.46, max(w, h) * 0.78)
        bg.setColorAt(0.0, QColor(3, 7, 12, 255))
        bg.setColorAt(0.65, QColor(1, 2, 4, 255))
        bg.setColorAt(1.0, QColor(0, 0, 0, 255))
        p.fillRect(self.rect(), bg)

        visible = [c for c in self._cards if c.rect.width() > 1]
        if self._focus is not None:
            self._paint_focus(p, visible)
        else:
            # 远的先画，近的后画
            for card in sorted(visible, key=lambda c: c.z, reverse=True):
                a = self._card_alpha(card)
                if card is self._candidate:
                    # 准星压着的这张不要被近处淡出压暗，否则“指着它却看不清”
                    a = max(a, 0.82)
                self._draw_card(p, card, card.rect, a,
                                candidate=(card is self._candidate))
            self._paint_reticle(p, self._candidate is not None)

        self._paint_hint(p)
        p.end()

    def _paint_focus(self, painter, visible):
        f = self._focus
        card = f["card"]
        progress = _smoothstep(f["t"])
        if f["phase"] == "in":
            other_alpha = 1.0 - progress
        else:
            other_alpha = progress
        for c in sorted(visible, key=lambda c: c.z, reverse=True):
            if c is card:
                continue
            self._draw_card(painter, c, c.rect,
                            self._card_alpha(c) * other_alpha)
        # 主图继续在原来位置变暗，把画面压成纯黑底，再画飞出的主图
        painter.fillRect(self.rect(), QColor(0, 0, 0, int(70 * progress)))
        rect = self._focus_rect(f)
        self._draw_card(painter, card, rect, 1.0, selected=True)

    def _paint_reticle(self, painter, has_candidate):
        cx, cy = self.width() / 2.0, self.height() / 2.0
        col = QColor(255, 198, 110, 200) if has_candidate else QColor(105, 185, 235, 115)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(col, 1.0))
        # 有候选时准星收一点：视觉上“抓住”了，同时给进度弧让位
        r = 10.0 if has_candidate else 9.0
        painter.drawEllipse(QPointF(cx, cy), r, r)
        painter.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 90), 1.0))
        painter.drawLine(QPointF(cx - r - 7, cy), QPointF(cx - r + 1, cy))
        painter.drawLine(QPointF(cx + r - 1, cy), QPointF(cx + r + 7, cy))
        painter.drawLine(QPointF(cx, cy - r - 7), QPointF(cx, cy - r + 1))
        painter.drawLine(QPointF(cx, cy + r - 1), QPointF(cx, cy + r + 7))
        painter.setBrush(QColor(col.red(), col.green(), col.blue(), 180))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), 1.8, 1.8)

        # 捏合保持进度：绕准星补一段弧，快满时说明“马上就选中”
        if has_candidate and self._pinch_hold > 0.02:
            t = _clamp(self._pinch_hold, 0.0, 1.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(255, 214, 140, 90 + int(120 * t)), 2.2))
            ring = QRectF(cx - r - 7.0, cy - r - 7.0, 2 * (r + 7.0), 2 * (r + 7.0))
            painter.drawArc(ring, 90 * 16, -int(360 * 16 * t))

    def _paint_hint(self, painter):
        now = time.perf_counter()
        if self._notice and now < self._notice_until:
            painter.setFont(QFont("Microsoft YaHei", 10))
            painter.setPen(QColor(255, 185, 120, 180))
            painter.drawText(QRectF(0, 18, self.width(), 28),
                             Qt.AlignmentFlag.AlignCenter, self._notice)
        if self._focus is not None:
            text = "再捏合一次退出"
            alpha = 120
        elif now < self._hint_until:
            text = "右手前推 / 后拉：前进 / 后退    左手捏合拖动：环顾    对准图片捏合：选中    Esc 退出"
            alpha = 135
        else:
            return
        painter.setFont(QFont("Microsoft YaHei", 10))
        painter.setPen(QColor(145, 190, 225, alpha))
        painter.drawText(QRectF(0, self.height() - 46, self.width(), 30),
                         Qt.AlignmentFlag.AlignCenter, text)

    def _draw_card(self, painter, card, rect, alpha,
                   selected=False, candidate=False):
        if rect.width() < 4 or alpha <= 0.01:
            return
        painter.save()
        painter.setOpacity(_clamp(alpha, 0.0, 1.0))

        # 1) 光晕：图片主色偏冷一点，暗照片也能看到一圈柔光
        center = rect.center()
        radius = max(rect.width(), rect.height()) * (0.75 if selected else 0.58)
        tint = card.tint
        glow_rgb = (int(tint.red() * 0.55 + 120 * 0.45),
                    int(tint.green() * 0.55 + 160 * 0.45),
                    int(tint.blue() * 0.55 + 205 * 0.45))
        glow = QRadialGradient(center, max(16.0, radius))
        # 候选时把光晕提亮一档，让人在捏合前就看清"现在会选中哪张"
        gain = 1.55 if candidate and not selected else 1.0
        glow.setColorAt(0.0, QColor(glow_rgb[0], glow_rgb[1], glow_rgb[2],
                                    int((92 if selected else 48) * gain)))
        glow.setColorAt(0.46, QColor(glow_rgb[0], glow_rgb[1], glow_rgb[2],
                                     int((38 if selected else 22) * gain)))
        glow.setColorAt(1.0, QColor(glow_rgb[0], glow_rgb[1], glow_rgb[2], 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(center, radius, radius * 0.76)
        if selected:
            outer = QRadialGradient(center, max(24.0, radius * 1.55))
            outer.setColorAt(0.0, QColor(glow_rgb[0], glow_rgb[1], glow_rgb[2], 34))
            outer.setColorAt(0.55, QColor(glow_rgb[0], glow_rgb[1], glow_rgb[2], 12))
            outer.setColorAt(1.0, QColor(glow_rgb[0], glow_rgb[1], glow_rgb[2], 0))
            painter.setBrush(outer)
            painter.drawEllipse(center, radius * 1.55, radius * 1.18)

        # 2) 卡片底：深色渐变 + 细边，图片本身完整放进去
        r = rect
        rad = max(6.0, min(16.0, r.height() * 0.035))
        bg = QLinearGradient(r.topLeft(), r.bottomRight())
        bg.setColorAt(0.0, QColor(16, 23, 34, 238))
        bg.setColorAt(0.55, QColor(9, 14, 22, 232))
        bg.setColorAt(1.0, QColor(4, 7, 12, 226))
        painter.setPen(QPen(QColor(170, 210, 250,
                                   76 if selected else (64 if candidate else 42)), 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(r, rad, rad)

        # 3) 图片：等比放进卡片内，横竖图都不裁切
        pad = max(4.0, r.height() * 0.035)
        inner = r.adjusted(pad, pad, -pad, -pad)
        if inner.width() > 2 and inner.height() > 2:
            pw, ph = card.pixmap.width(), card.pixmap.height()
            scale = min(inner.width() / max(1.0, pw), inner.height() / max(1.0, ph))
            iw, ih = pw * scale, ph * scale
            target = QRectF(inner.center().x() - iw / 2.0,
                            inner.center().y() - ih / 2.0, iw, ih)
            path = QPainterPath()
            path.addRoundedRect(inner, max(3.0, rad - 2.0), max(3.0, rad - 2.0))
            painter.setClipPath(path)
            painter.drawPixmap(target, card.pixmap, QRectF(card.pixmap.rect()))
            painter.setClipping(False)
            painter.setPen(QPen(QColor(220, 238, 255, 24), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(inner, max(3.0, rad - 2.0), max(3.0, rad - 2.0))

        if candidate:
            painter.setPen(QPen(QColor(255, 198, 110, 150), 1.6))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(r.adjusted(-3, -3, 3, 3), rad + 3, rad + 3)
        if selected:
            painter.setPen(QPen(QColor(160, 220, 255, 55), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(r.adjusted(-2, -2, 2, 2), rad + 2, rad + 2)
        painter.restore()

    # ---------------- input / lifecycle ----------------
    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._focus is not None:
            # 窗口变化时把目标保持在 60% 屏高
            card = self._focus["card"]
            th = self.height() * FOCUS_H
            tw = th * CARD_ASPECT
            if tw > self.width() * 0.90:
                tw = self.width() * 0.90
                th = tw / CARD_ASPECT
            self._focus["to"] = QRectF((self.width() - tw) / 2.0,
                                       (self.height() - th) / 2.0, tw, th)
            self._focus["origin"] = QRectF(self._focus["origin"])
            card.rect = QRectF(card.rect)
        self.update()

    def keyPressEvent(self, e):
        key = e.key()
        if key == Qt.Key.Key_Escape:
            if self._focus is not None:
                self._request_exit_focus()
            else:
                self.window().close()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._focus is not None:
                self._request_exit_focus()
            elif self._candidate is not None:
                self._begin_focus(self._candidate)
        elif key == Qt.Key.Key_F11:
            w = self.window()
            w.showNormal() if w.isFullScreen() else w.showFullScreen()
        elif key == Qt.Key.Key_W:
            self._key_forward = 1.0
        elif key == Qt.Key.Key_S:
            self._key_forward = -1.0
        elif key == Qt.Key.Key_Left:
            self.yaw_target -= 0.07
        elif key == Qt.Key.Key_Right:
            self.yaw_target += 0.07
        elif key == Qt.Key.Key_Up:
            self.pitch_target = _clamp(self.pitch_target + 0.07, -1.18, 1.18)
        elif key == Qt.Key.Key_Down:
            self.pitch_target = _clamp(self.pitch_target - 0.07, -1.18, 1.18)
        e.accept()

    def keyReleaseEvent(self, e):
        if e.key() in (Qt.Key.Key_W, Qt.Key.Key_S):
            self._key_forward = 0.0
        e.accept()

    def mouseMoveEvent(self, e):
        # 鼠标兜底：按住左键拖动也能环顾；不显示鼠标指针
        if self._last_mouse is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            dx = e.position().x() - self._last_mouse.x()
            dy = e.position().y() - self._last_mouse.y()
            self.yaw_target += dx * 2.8
            self.pitch_target = _clamp(self.pitch_target - dy * 2.4, -1.18, 1.18)
        self._last_mouse = e.position()
        self.update()

    def mousePressEvent(self, e):
        self._last_mouse = e.position()
        if e.button() == Qt.MouseButton.LeftButton:
            if self._focus is not None:
                self._request_exit_focus()
            elif self._candidate is not None:
                self._begin_focus(self._candidate)

    def wheelEvent(self, e):
        if self._focus is None:
            # 滚轮直接沿视线推拉，作为没有摄像头时的兜底
            _, _, f = self._basis()
            self.pos += f * self._soft_step((e.angleDelta().y() / 120.0) * 0.20)
            n = float(np.linalg.norm(self.pos))
            if n > MAX_RADIUS:
                self.pos = self.pos * (MAX_RADIUS / n)
