# -*- coding: utf-8 -*-
"""回忆长廊的检测器：gesture_core.HandTracker 的薄封装。

双手模式（num_hands=2），镜像必须开，否则左右手会搞反。
"""
import sys
from pathlib import Path

import cv2

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from gesture_core import HandTracker  # noqa: E402


class MemoryGalleryDetector(HandTracker):
    def __init__(self, model_path, on_hands, num_hands=2,
                 cam_size=(480, 360), infer_interval=0.016):
        def _callback(hands, frame):
            # 左右手交给模型给的 handedness，横坐标只在标签缺失时兜底
            on_hands(hands, list(self.labels))

        super().__init__(
            model_path,
            on_hands=_callback if on_hands else None,
            num_hands=num_hands,
            cam_size=cam_size,
            infer_interval=infer_interval,
            mirror=True,
            draw=False,
            cam_fps=30,
        )

    def _open_camera(self):
        """MSMF 在这台机器的摄像头上比 DSHOW 高几帧，失败再逐级回退。"""
        cap = cv2.VideoCapture(self.cam_index, cv2.CAP_MSMF)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(self.cam_index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(self.cam_index)
        if not cap.isOpened():
            cap.release()
            return None
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cam_w)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cam_h)
        cap.set(cv2.CAP_PROP_FPS, self.cam_fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap
