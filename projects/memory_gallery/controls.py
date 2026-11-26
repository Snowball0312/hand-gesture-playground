# -*- coding: utf-8 -*-
"""回忆长廊的手势规则层：只吃关键点，输出控制量，不依赖 Qt。

原来这些阈值和状态机全塞在 gallery.py 的 on_hands() 里，改手感只能靠
上机试，也没法做回归。拆出来之后 tests/test_gallery.py 用合成关键点就能
把左右手分配、推拉、捏合防抖、准星拾取逐条验掉。
"""
import math

from gesture_core import hand_center_x, openness, pinch_ratio

# 捏合阈值：选中 0.27，退出更严一点（0.25），手抖不容易把放大后的图关掉
PINCH_SELECT = 0.27
PINCH_EXIT = 0.25
PINCH_LOOK = 0.30

# 捏合要按住多久才算“一次动作”，以及两次动作之间的最短间隔
PINCH_HOLD = 0.10
PINCH_COOLDOWN = 0.28

# 右手推拉：死区、满速尺度、限速
DEAD_ZONE = 0.022
FULL_SCALE = 0.075
MAX_SPEED = 3.0
HAND_GRACE = 0.22          # 检测掉帧的宽限，过了才彻底停下
CALM_TIME = 0.55           # 手停住多久后基准开始跟随

# 左手环顾：死区、满增益位移、yaw/pitch 增益
# 增益比第一版整体降了一半：原来食指挪 10cm 画面就甩过去，很难停在想看的
# 位置。现在小幅拖动只给 0.32 倍、大幅最多 0.90 倍，同时死区放到 0.002，
# 手悬在空中的自然抖动不会带着画面漂。
GAZE_DEAD = 0.0020
GAZE_FULL = 0.030
GAZE_YAW = 3.4
GAZE_PITCH = 2.8
GAZE_MAX_STEP = 0.10       # 单帧转角上限（约 5.7°），坏帧不会把画面甩飞

# 候选换人前要稳定这么久
CAND_LOCK = 0.13

# 相机软边界：离活动范围边缘还有 SOFT_ZONE 就开始减速
SOFT_ZONE = 0.55

# 近处淡出：卡高占屏高的比例超过这个区间就把卡片压暗
NEAR_COVER = (0.58, 1.02)
NEAR_FLOOR = 0.16


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def soft_limit(step, room, zone=SOFT_ZONE):
    """沿视线走 step 时按剩余空间压缩，越靠近边界推得越慢。

    room 是到活动范围边缘还剩多少。用 smoothstep 收尾，到边界正好为 0，
    所以手一直往前推是“逐渐停住”，而不是撞一下墙、速度被砍掉再顿一下。
    """
    if step <= 0.0:
        return step
    if room >= zone:
        return step
    if room <= 1e-4:
        return 0.0
    t = _clamp(room / zone, 0.0, 1.0)
    return step * t * t * (3.0 - 2.0 * t)


def near_fade(cover):
    """卡片占屏高比例 → 不透明度。

    站得太近时一张图会把整个视野糊死，什么都看不见。按占比压暗之后既还能
    看清这张，也能透过它看到后面的空间。
    """
    lo, hi = NEAR_COVER
    if cover <= lo:
        return 1.0
    t = _clamp((cover - lo) / (hi - lo), 0.0, 1.0)
    return NEAR_FLOOR + (1.0 - NEAR_FLOOR) * (1.0 - t)


def _gain(d, dead, full):
    """死区 + 非线性增益，返回位移量（和输入同量纲）。

    小幅度拖动只给 0.42 倍增益，画面更稳；大幅度最多到 0.94 倍，转头跟得上。
    注意不能直接归一化成 0~1 再乘系数，那会把增益放大几十倍。
    """
    if d <= dead:
        return 0.0
    t = _clamp((d - dead) / (full - dead), 0.0, 1.0)
    return (d - dead) * (0.42 + 0.52 * t)


def palm_scale(lm):
    """手掌尺度，用来判断手离摄像头远近。

    取“腕到中指掌根”和“掌宽（食指根到小指根）”的较大者：手掌侧转时前者
    被压扁、后者撑开，取大的那个对旋转更稳。返回值第二项是可信度，手掌
    侧对镜头时 z 跨度变大，2D 尺度本身就不可信。
    """
    span = math.hypot(lm[0].x - lm[9].x, lm[0].y - lm[9].y)
    width = math.hypot(lm[5].x - lm[17].x, lm[5].y - lm[17].y)
    scale = max(span, width * 0.95)
    tilt = abs(lm[5].z - lm[17].z) / max(1e-4, scale)
    conf = 1.0 if tilt < 0.35 else _clamp(1.0 - (tilt - 0.35) / 0.30, 0.0, 1.0)
    return scale, conf


class HandSplitter:
    """把一帧里的手分成左右。

    优先用模型给的 handedness：手越过画面中线时横坐标会骗人（左手跑到右半
    就变成“右手”了），标签不会。但“标签 → 屏幕哪一侧”的对应关系跟平台、
    镜像设置有关，所以头几帧先投票学一次，定下来就不再改。标签缺失、或者
    两只手被标成同一侧时，退回横坐标。
    """

    def __init__(self):
        # 先信模型的镜像约定（flip=False），学定之后再纠正；这样第一帧就能
        # 正确处理“手越过中线”，不用等学习收敛
        self.flip = False
        self._vote = 0
        self._frozen = False

    def split(self, hands, labels=None):
        hands = list(hands or [])
        if not hands:
            return None, None
        labels = list(labels or [])
        if len(labels) == len(hands) and all(labels):
            self._learn(hands, labels)
            left = right = None
            for lm, lab in zip(hands, labels):
                if (lab == "Right") != bool(self.flip):
                    right = right or lm
                else:
                    left = left or lm
            if len(hands) == 1 or (left is not None and right is not None):
                return left, right
        return self._by_x(hands)

    def _learn(self, hands, labels):
        if self._frozen:
            return
        xs = [hand_center_x(lm) for lm in hands]
        if len(hands) > 1 and max(xs) - min(xs) < 0.20:
            return             # 两只手叠在一起，这一帧不能当证据
        for lm, lab, x in zip(hands, labels, xs):
            if abs(x - 0.5) < 0.12:
                continue       # 靠近中线的手分不清
            implied = (lab == "Right") != (x >= 0.5)
            self._vote = _clamp(self._vote + (1 if implied else -1), -12, 12)
        if self._vote >= 8:
            self.flip, self._frozen = True, True
        elif self._vote <= -8:
            self.flip, self._frozen = False, True

    @staticmethod
    def _by_x(hands):
        if len(hands) == 1:
            return (hands[0], None) if hand_center_x(hands[0]) < 0.5 else (None, hands[0])
        ordered = sorted(hands, key=hand_center_x)
        return ordered[0], ordered[-1]


class DepthControl:
    """右手张开：手掌变大 = 靠近镜头 = 前进。"""

    def __init__(self):
        self._ema = None
        self._base = None
        self._calm = 0.0
        self._last = 0.0
        self._seen = 0.0

    def reset(self):
        self._ema = None
        self._base = None
        self._calm = 0.0
        self._last = 0.0

    def update(self, right, now, dt, pinched):
        if right is None:
            lost = now - self._seen
            if lost > HAND_GRACE:
                self.reset()
                return 0.0
            # 检测掉帧：保留上一速度并快速衰减，画面不会一抽一抽
            self._last *= math.exp(-lost * 9.0)
            return self._last
        self._seen = now
        if pinched or openness(right) <= 0.42:
            self.reset()
            return 0.0

        scale, conf = palm_scale(right)
        alpha = 0.28 * (0.35 + 0.65 * conf)
        self._ema = scale if self._ema is None else self._ema + (scale - self._ema) * alpha
        if conf < 0.20:
            self._last = 0.0
            return 0.0

        span = self._ema
        if self._base is None:
            self._base = span
            self._calm = 0.0
            self._last = 0.0
            return 0.0

        delta = span - self._base
        if abs(delta) < DEAD_ZONE:
            # 手停住后基准慢慢跟上，否则人不动画面却一直往前飘
            self._calm += dt
            if self._calm > CALM_TIME:
                self._base += (span - self._base) * min(1.0, dt * 1.2)
            self._last = 0.0
            return 0.0

        self._calm = 0.0
        # 死区只做"门槛"，过了门槛立刻按原来的线性增益跟上：
        # 推拉要的是跟手，压得太软会像拖不动
        v = _clamp((abs(delta) - DEAD_ZONE * 0.5) / FULL_SCALE, 0.0, 1.0) * MAX_SPEED
        self._last = v if delta > 0 else -v
        return self._last


class GazeControl:
    """左手捏合拖动：横向转头，纵向抬头/低头。"""

    def __init__(self):
        self._prev = None

    def reset(self):
        self._prev = None

    def update(self, left, dt):
        if left is None or pinch_ratio(left) >= PINCH_LOOK:
            self._prev = None
            return 0.0, 0.0
        tip = (left[8].x, left[8].y)
        prev = self._prev
        self._prev = tip
        if prev is None:
            return 0.0, 0.0
        dx, dy = tip[0] - prev[0], tip[1] - prev[1]
        if abs(dx) > 0.30 or abs(dy) > 0.28:
            return 0.0, 0.0      # 手刚被重新捕获，这一跳不是拖动
        # 按回调间隔归一，30fps 为基准，换机器时手感不会变
        k = _clamp(dt / 0.033, 0.4, 1.8) if dt > 0 else 1.0
        yaw = GAZE_YAW * k * math.copysign(_gain(abs(dx), GAZE_DEAD, GAZE_FULL), dx)
        pitch = GAZE_PITCH * k * math.copysign(_gain(abs(dy), GAZE_DEAD, GAZE_FULL), dy)
        # 再上一层硬上限：偶尔一帧关键点抖得厉害，也不至于把视角甩出去
        yaw = _clamp(yaw, -GAZE_MAX_STEP, GAZE_MAX_STEP)
        pitch = _clamp(pitch, -GAZE_MAX_STEP, GAZE_MAX_STEP)
        return yaw, pitch


class PinchGate:
    """捏合 → 一次动作。

    两道保护：必须保持 PINCH_HOLD 秒（手抖一下不算），两次动作之间至少隔
    PINCH_COOLDOWN 秒（选中之后手指还没松开，不会被当成“再捏一次退出”）。
    一次捏合只会触发一次，按住不放不会连发。
    """

    def __init__(self):
        self._start = None
        self._fired = False
        self._last = -1e9
        self.progress = 0.0

    def reset(self):
        self._start = None
        self._fired = False
        self.progress = 0.0

    def update(self, active, now):
        if not active:
            self._start = None
            self._fired = False
            self.progress = 0.0
            return False
        if self._start is None:
            self._start = now
        held = now - self._start
        self.progress = _clamp(held / PINCH_HOLD, 0.0, 1.0)
        if not self._fired and held >= PINCH_HOLD and (now - self._last) >= PINCH_COOLDOWN:
            self._fired = True
            self._last = now
            return True
        return False


class ReticlePicker:
    """准星落在哪张卡片上。

    原来是比“卡片中心离屏幕中心多远”，近处的大卡片边缘已经压到准星、
    中心却还在画面外，人就会觉得“我明明指着它为什么不亮”。现在以准星是否
    命中矩形为准，命中多张时按距离、面积、深度加权；候选换人要先稳定
    CAND_LOCK 秒，走路时不会来回闪。
    """

    def __init__(self):
        self.current = None
        self._pending = None

    def reset(self):
        self.current = None
        self._pending = None

    def update(self, items, center, now, screen):
        sw, sh = screen
        hits = [(cid, rect, z) for cid, rect, z in items
                if _contains(rect, center)]
        best, best_score = None, -1.0
        for cid, rect, z in hits:
            x, y, w, h = rect
            d = math.hypot(center[0] - (x + w / 2.0), center[1] - (y + h / 2.0))
            prox = 1.0 / (1.0 + (d / max(1.0, 0.5 * min(w, h))) ** 2)
            depth = 1.0 / (1.0 + max(0.0, z - 2.0) * 0.25)
            area = _clamp((w * h) / max(1.0, 0.35 * sw * sh), 0.0, 1.0)
            # 深度占大头：两张卡都压在准星上时，挡在前面那张才是你看到的
            score = 0.45 * depth + 0.45 * prox + 0.10 * area
            if score > best_score:
                best, best_score = cid, score

        if best is self.current:
            self._pending = None
            return self.current
        if self._pending is None or self._pending[0] is not best:
            self._pending = (best, now)
            return self.current
        if now - self._pending[1] >= CAND_LOCK:
            self.current = best
            self._pending = None
        return self.current


def _contains(rect, pt):
    x, y, w, h = rect
    return x <= pt[0] <= x + w and y <= pt[1] <= y + h


class GalleryControls:
    """把一帧关键点翻译成相机指令和“选中/退出”事件。"""

    def __init__(self):
        self.splitter = HandSplitter()
        self.depth = DepthControl()
        self.gaze = GazeControl()
        self.gate = PinchGate()
        self.picker = ReticlePicker()
        self._t_prev = None

    def update(self, hands, labels, now, in_focus):
        dt = 0.033 if self._t_prev is None else _clamp(now - self._t_prev, 0.008, 0.12)
        self._t_prev = now

        left, right = self.splitter.split(hands, labels)
        ratio = pinch_ratio(right) if right is not None else 9.9
        pinched = ratio < (PINCH_EXIT if in_focus else PINCH_SELECT)
        fired = self.gate.update(pinched, now)

        if in_focus:
            # 选中期间镜头完全冻结，只有“再捏一次”有意义
            self.depth.reset()
            self.gaze.reset()
            move, dyaw, dpitch = 0.0, 0.0, 0.0
        else:
            move = self.depth.update(right, now, dt, pinched)
            dyaw, dpitch = self.gaze.update(left, dt)

        return {
            "left": left, "right": right,
            "pinched": pinched, "hold": self.gate.progress,
            "fired": fired, "move": move,
            "dyaw": dyaw, "dpitch": dpitch,
        }
