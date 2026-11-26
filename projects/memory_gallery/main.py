# -*- coding: utf-8 -*-
"""回忆长廊 Windows 桌面入口。

启动时选 8 张图；之后用摄像头手势浏览：
  右手张开前推 / 后拉 = 前进 / 后退
  左手捏合拖动 = 环顾
  视线中心对准图片 + 右手捏合 = 选中；再捏合退出
"""
import sys
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QApplication, QFileDialog, QMainWindow,
                             QMessageBox)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from detector import MemoryGalleryDetector  # noqa: E402
from gallery import GalleryWidget  # noqa: E402

MODEL_PATH = str(ROOT / "assets" / "hand_landmarker.task")
IMAGE_FILTER = "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)"


class Bridge(QObject):
    signal = pyqtSignal(object)


class GalleryWindow(QMainWindow):
    def __init__(self, paths):
        super().__init__()
        self.setWindowTitle("回忆长廊 · Memory Gallery")
        self.resize(1280, 800)
        self.gallery = GalleryWidget(paths)
        self.setCentralWidget(self.gallery)
        self.bridge = Bridge()
        self.bridge.signal.connect(self._deliver)
        self.det = None
        if Path(MODEL_PATH).exists():
            try:
                self.det = MemoryGalleryDetector(MODEL_PATH, on_hands=self._emit)
                self.det.start()
            except Exception as e:
                self.gallery.show_notice(f"手势检测启动失败：{e}；可用键鼠操作")
        else:
            self.gallery.show_notice("缺少 hand_landmarker.task；可用键鼠操作")
        QTimer.singleShot(1200, self._check_camera)

    def _emit(self, hands, labels):
        self.bridge.signal.emit((hands, labels))

    def _deliver(self, payload):
        # 检测线程在主线程之外，只通过信号把这一帧交过去
        hands, labels = payload
        self.gallery.on_hands(hands, labels)

    def _check_camera(self):
        if self.det is not None and self.det.error:
            self.gallery.show_notice(
                f"{self.det.error}；可先用 W/S、方向键、回车操作")

    def closeEvent(self, e):
        try:
            if self.det is not None:
                self.det.stop()
                self.det.join(2000)
        except Exception:
            pass
        super().closeEvent(e)


def pick_images():
    while True:
        paths, _ = QFileDialog.getOpenFileNames(
            None, "选择 8 张回忆照片", str(Path.home() / "Pictures"),
            IMAGE_FILTER)
        if not paths:
            return []
        if len(paths) == 8:
            return paths
        QMessageBox.information(
            None, "需要 8 张",
            f"现在选了 {len(paths)} 张，请正好选择 8 张图片。")


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Memory Gallery")
    app.setFont(QFont("Microsoft YaHei", 10))

    args = sys.argv[1:]
    if args[:1] == ["--images"]:
        paths = args[1:]
        if len(paths) != 8:
            print("--images 需要正好 8 个路径")
            return 2
    else:
        paths = pick_images()
        if not paths:
            return 0

    try:
        win = GalleryWindow(paths)
    except Exception as e:
        QMessageBox.critical(None, "图片读取失败", str(e))
        return 1

    win.showFullScreen()
    win.gallery.setFocus()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
