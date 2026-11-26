# -*- coding: utf-8 -*-
"""回忆长廊手势规则层自检：不接摄像头、不开窗口，直接跑

    py -3.12 tests/test_gallery.py

覆盖 P0 那几条：左右手分配（含手越过中线）、推拉尺度与丢手宽限、
捏合保持与冷却、环顾死区、准星命中与候选锁定。
"""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "projects" / "memory_gallery"))

from synth_hands import P, make_hand, transform  # noqa: E402
import controls as C  # noqa: E402
from gesture_core import pinch_ratio  # noqa: E402

DT = 1.0 / 30.0
SCREEN = (1920, 1080)
CENTER = (960.0, 540.0)

passed = 0


def check(cond, msg):
    global passed
    assert cond, msg
    passed += 1
    print(f"PASS {msg}")


def open_hand(dx=0.0, scale=1.0):
    return transform(make_hand(True, True, True, True), scale=scale, dx=dx)


def pinch_hand(dx=0.0, gap=0.0):
    """捏合手；gap>0 时把食指尖往回挪一点，用来落到两个阈值之间。"""
    lm = transform(make_hand(True, False, False, False, pinch=True), dx=dx)
    if gap:
        lm[8] = P(lm[8].x, lm[8].y + gap, lm[8].z)
    return lm


def wide_palm(lm, k=2.1):
    """把掌宽拉大、同时整体缩小：模拟手掌侧转，腕到掌根被压扁。"""
    out = [P(p.x, p.y, p.z) for p in lm]
    cx = (out[5].x + out[17].x) / 2.0
    for i in (5, 9, 13, 17):
        out[i].x = cx + (out[i].x - cx) * k
    return out


# ---------------------------------------------------------------- 左右手
def test_handedness():
    print("\n[左右手]")
    sp = C.HandSplitter()
    crossed = open_hand(dx=0.30)          # 左手跑到画面右半边
    left, right = sp.split([crossed], ["Left"])
    check(left is crossed and right is None,
          "标签是 Left 的手，即使跑到画面右侧也算左手")

    far_right = open_hand(dx=0.30)
    left, right = sp.split([far_right], ["Right"])
    check(right is far_right and left is None, "标签是 Right 的手算右手")

    # 两只手顺序打乱也要按标签配对
    lo, ro = open_hand(dx=-0.20), open_hand(dx=0.20)
    left, right = sp.split([ro, lo], ["Right", "Left"])
    check(left is lo and right is ro, "左右手不按画面顺序、按模型标签配对")

    # 标签缺失 → 退回横坐标
    sp2 = C.HandSplitter()
    left, right = sp2.split([lo, ro], [])
    check(left is lo and right is ro, "没有标签时按掌心横坐标分左右")

    # 两只手标成同一侧 → 也退回横坐标
    sp3 = C.HandSplitter()
    left, right = sp3.split([lo, ro], ["Left", "Left"])
    check(left is lo and right is ro, "两只手标签冲突时退回横坐标")


def test_handedness_learn():
    print("\n[标签映射自校准]")
    sp = C.HandSplitter()
    lo, ro = open_hand(dx=-0.22), open_hand(dx=0.22)
    for _ in range(10):
        sp.split([lo, ro], ["Right", "Left"])   # 平台把标签整体弄反了
    check(sp.flip is True, "连续观察到标签反了，会学成反向映射")
    left, right = sp.split([lo, ro], ["Right", "Left"])
    check(left is lo and right is ro, "学到反向映射后仍能把左手判成左手")

    # 学定之后不再来回改
    for _ in range(10):
        sp.split([lo, ro], ["Left", "Right"])
    check(sp.flip is True, "映射学定后不再被后续帧改写")


# ---------------------------------------------------------------- 推拉
def test_depth():
    print("\n[右手推拉]")
    d = C.DepthControl()
    t = 0.0

    def step(hand, dt=DT):
        nonlocal t
        t += dt
        return d.update(hand, t, dt, False)

    step(open_hand())
    check(abs(step(open_hand())) < 1e-9, "手不动时不前进也不后退")

    v = 0.0
    for _ in range(8):
        v = step(open_hand(scale=1.20))
    check(v > 0.5, f"手掌变大 → 前进（速度 {v:.2f}）")

    d.reset()
    step(open_hand())
    v = 0.0
    for _ in range(8):
        v = step(open_hand(scale=0.80))
    check(v < -0.5, f"手掌变小 → 后退（速度 {v:.2f}）")

    d.reset()
    step(open_hand())
    v = 0.0
    for _ in range(8):
        v = step(open_hand(scale=1.08))     # 只变 8%，落在死区里
    check(abs(v) < 1e-9, "小幅变化落在死区，画面不抖")

    # 手掌侧转：腕到掌根被压扁，但掌宽撑开，尺度应该基本不变
    d.reset()
    step(open_hand())
    rotated = wide_palm(open_hand(scale=0.82))
    v = 0.0
    for _ in range(10):
        v = step(rotated)
    check(abs(v) < 1e-9, "手掌侧转不再被误判成后退")

    # 丢手宽限
    d.reset()
    step(open_hand())                   # 先在原位校一次基准
    for _ in range(8):
        v = step(open_hand(scale=1.20))
    check(v > 0.5, "先跑起速度")
    t += 0.08
    slow = d.update(None, t, DT, False)
    check(0.0 < slow < v, f"丢失 80ms：保留速度并衰减（{v:.2f} → {slow:.2f}）")
    t += 0.20
    check(d.update(None, t, DT, False) == 0.0, "丢失超过 220ms：彻底停下")

    # 捏合时不动
    d.reset()
    step(open_hand())
    check(d.update(pinch_hand(gap=0.02), t + DT, DT, True) == 0.0,
          "右手捏合时不响应推拉")


# ---------------------------------------------------------------- 捏合
def test_pinch_gate():
    print("\n[捏合门控]")
    g = C.PinchGate()
    check(not g.update(True, 0.00), "刚捏上不触发")
    check(not g.update(True, 0.05), "保持 50ms 还不触发")
    check(g.update(True, 0.12), "保持到 120ms 才触发")
    check(not g.update(True, 0.60), "按住不放不会连发")

    g = C.PinchGate()
    g.update(True, 0.00)
    fire1 = g.update(True, 0.12)
    g.update(False, 0.13)
    g.update(True, 0.15)
    fire2 = g.update(True, 0.26)
    fire3 = g.update(True, 0.45)
    check(fire1, "第一次捏合触发")
    check(not fire2, "冷却期（280ms）内再捏不触发")
    check(fire3, "冷却过后再捏可以触发")


def test_pinch_thresholds():
    print("\n[选中/退出阈值]")
    base = pinch_hand(dx=0.22)
    palm = math.hypot(base[0].x - base[9].x, base[0].y - base[9].y)
    need = 0.26 * palm                      # 目标捏合度，落在 0.25~0.27 之间
    dx0 = base[8].x - base[4].x
    dy0 = base[8].y - base[4].y
    gap = math.sqrt(max(0.0, need * need - dx0 * dx0)) - dy0
    hand = pinch_hand(dx=0.22, gap=gap)
    ratio = pinch_ratio(hand)
    check(C.PINCH_EXIT < ratio < C.PINCH_SELECT,
          f"构造出介于两个阈值之间的捏合度 {ratio:.3f}")

    ctl = C.GalleryControls()
    res = ctl.update([hand], ["Right"], 0.0, False)
    check(res["pinched"], "自由浏览时这个捏合度算捏合（阈值 0.27）")
    ctl2 = C.GalleryControls()
    res = ctl2.update([hand], ["Right"], 0.0, True)
    check(not res["pinched"], "选中状态下同一姿势不算捏合（阈值 0.25）")


# ---------------------------------------------------------------- 环顾
def test_gaze():
    print("\n[左手环顾]")
    g = C.GazeControl()
    home = pinch_hand(dx=-0.22)
    check(g.update(home, DT) == (0.0, 0.0), "第一帧只记位置，不转头")

    moved = pinch_hand(dx=-0.20)
    yaw, pitch = g.update(moved, DT)
    check(yaw > 0, f"左手右拖 → 向右转（{yaw:+.3f}）")
    check(yaw < 0.06, f"单帧转角明显降下来了（{yaw:+.3f} rad，旧版约 0.08）")
    check(abs(pitch) < 1e-9, "纯横向拖动不影响俯仰")

    g.reset()
    g.update(home, DT)
    tiny = pinch_hand(dx=-0.22)
    tiny[8] = P(tiny[8].x + 0.0008, tiny[8].y, 0.0)   # 落在死区里的小抖
    yaw, _ = g.update(tiny, DT)
    check(yaw == 0.0, "死区内的小抖动不转头")

    g.reset()
    g.update(home, DT)
    jump = pinch_hand(dx=0.20)                        # 手被重新捕获的大跳
    check(g.update(jump, DT) == (0.0, 0.0), "重新捕获时的大跳被丢弃")

    g.reset()
    g.update(home, DT)
    fast = pinch_hand(dx=-0.02)                       # 一帧挪了 0.20，幅度大到不合理
    yaw, _ = g.update(fast, DT)
    check(abs(yaw) <= C.GAZE_MAX_STEP + 1e-9,
          f"单帧转角有硬上限（{yaw:+.3f} ≤ {C.GAZE_MAX_STEP}）")

    g.reset()
    g.update(home, DT)
    no_pinch = open_hand(dx=-0.20)
    check(g.update(no_pinch, DT) == (0.0, 0.0), "左手不捏合时不环顾")


# ---------------------------------------------------------------- 相机边界
def test_soft_limit():
    print("\n[软着陆]")
    step = 0.05
    check(C.soft_limit(step, 1.00) == step, "离边界还远时不做限制")
    check(abs(C.soft_limit(step, C.SOFT_ZONE) - step) < 1e-12, "刚进减速区几乎不减速")
    check(C.soft_limit(step, 0.0) == 0.0, "贴到边界位移为 0，不撞墙")

    # 单调：越往里越慢
    vals = [C.soft_limit(step, r) for r in (0.50, 0.40, 0.30, 0.20, 0.10, 0.02)]
    check(all(a > b for a, b in zip(vals, vals[1:])),
          f"剩余空间越小走得越慢（{' > '.join(f'{v:.4f}' for v in vals)}）")
    check(vals[1] > step * 0.7 and vals[-1] < step * 0.2, "两头分别是“几乎不限”和“几乎停住”")

    # 后退不该被限制
    check(C.soft_limit(-step, 0.0) == -step, "后退不受软边界影响")
    check(C.soft_limit(0.0, 0.0) == 0.0, "零位移还是零")


def test_near_fade():
    print("\n[近处淡出]")
    check(C.near_fade(0.30) == 1.0, "远处的卡片不受影响")
    check(C.near_fade(C.NEAR_COVER[0]) == 1.0, "占比刚到阈值时还是全不透明")
    check(abs(C.near_fade(C.NEAR_COVER[1]) - C.NEAR_FLOOR) < 1e-9,
          f"糊到整屏时压到 {C.NEAR_FLOOR:.2f}")
    mid = C.near_fade(0.87)                    # 相机顶到内圈时的典型占比
    check(0.35 < mid < 0.85, f"顶到最近处仍有 {mid:.2f}，能看清但不遮死")
    check(C.near_fade(2.0) >= C.NEAR_FLOOR, "占比再大也不会低过下限")


# ---------------------------------------------------------------- 准星
def test_reticle():
    print("\n[准星拾取]")
    # 近处大卡片：中心离屏幕中心 444px（旧逻辑 302px 阈值下选不中），
    # 但准星其实落在它的矩形里
    big = ("big", (-400.0, -800.0, 2600.0, 1800.0), 3.0)
    cx = big[1][0] + big[1][2] / 2.0
    cy = big[1][1] + big[1][3] / 2.0
    off = ((cx - CENTER[0]) ** 2 + (cy - CENTER[1]) ** 2) ** 0.5
    check(off > 0.28 * SCREEN[1],
          f"这张卡片的中心离屏幕中心 {off:.0f}px，超出旧的 28% 阈值")

    p = C.ReticlePicker()
    check(p.update([big], CENTER, 0.00, SCREEN) is None, "刚命中还在锁定期")
    check(p.update([big], CENTER, 0.10, SCREEN) is None, "锁定未满仍不算候选")
    check(p.update([big], CENTER, 0.14, SCREEN) == "big",
          "准星落在卡片内、稳定 130ms 后成为候选")

    # 两张都命中：近的更该被选中
    near = ("near", (900.0, 500.0, 130.0, 100.0), 3.0)
    far = ("far", (-200.0, -200.0, 2400.0, 1600.0), 8.0)
    p = C.ReticlePicker()
    p.update([near, far], CENTER, 0.00, SCREEN)
    check(p.update([near, far], CENTER, 0.16, SCREEN) == "near",
          "两张都命中时选更近的那张")

    # 换人需要稳定时间，避免移动中来回闪
    p = C.ReticlePicker()
    p.update([big], CENTER, 0.00, SCREEN)
    p.update([big], CENTER, 0.20, SCREEN)
    other = ("other", (860.0, 460.0, 200.0, 160.0), 2.0)
    check(p.update([other], CENTER, 0.21, SCREEN) == "big", "目标刚变时不立刻切换")
    check(p.update([other], CENTER, 0.21 + C.CAND_LOCK + 0.01, SCREEN) == "other",
          "新目标稳定后才切换")

    p = C.ReticlePicker()
    p.update([big], CENTER, 0.00, SCREEN)
    p.update([big], CENTER, 0.20, SCREEN)
    check(p.update([], CENTER, 0.21, SCREEN) == "big", "准星离开后候选还留一会儿")
    check(p.update([], CENTER, 0.21 + C.CAND_LOCK + 0.01, SCREEN) is None,
          "离开够久才真的取消候选")


# ---------------------------------------------------------------- 集成
def test_controls_integration():
    print("\n[整体]")
    ctl = C.GalleryControls()
    ro = open_hand(dx=0.22)
    ctl.update([ro], ["Right"], 0.0, False)
    res = ctl.update([ro], ["Right"], 0.033, False)
    check(res["right"] is ro and res["left"] is None, "只有右手时分配正确")

    lo = pinch_hand(dx=-0.22)
    res = ctl.update([ro, lo], ["Right", "Left"], 0.066, False)
    check(res["left"] is lo and res["right"] is ro, "双手时各就各位")

    focus = C.GalleryControls()
    res = focus.update([pinch_hand(dx=0.22)], ["Right"], 0.0, True)
    check(not res["fired"], "选中状态下刚捏上不会立刻退出")
    res = focus.update([pinch_hand(dx=0.22)], ["Right"], 0.15, True)
    check(res["fired"], "选中状态下保持 120ms 才退出")
    check(res["move"] == 0.0 and res["dyaw"] == 0.0, "选中期间镜头指令全为零")


def main():
    test_handedness()
    test_handedness_learn()
    test_depth()
    test_pinch_gate()
    test_pinch_thresholds()
    test_gaze()
    test_soft_limit()
    test_near_fade()
    test_reticle()
    test_controls_integration()
    print(f"\n全部通过：{passed} 项断言")


if __name__ == "__main__":
    main()
