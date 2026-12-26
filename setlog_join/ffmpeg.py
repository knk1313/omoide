"""ffmpeg の呼び出しをまとめる。"""

import subprocess

import numpy as np

from .runtime import tool


class FfmpegError(subprocess.CalledProcessError):
    """ffmpeg の失敗。ターミナルやログから原因が分かるよう、ffmpeg が出した理由も文字列に含める。"""

    def __str__(self) -> str:
        reason = (self.stderr or b"").decode("utf-8", errors="replace").strip()
        return f"{super().__str__()}\n{reason}" if reason else super().__str__()


def run(*args: str) -> bytes:
    try:
        result = subprocess.run([tool("ffmpeg"), "-v", "error", *args], capture_output=True, check=True)
    except subprocess.CalledProcessError as e:
        raise FfmpegError(e.returncode, e.cmd, e.output, e.stderr) from None
    return result.stdout


def gray_frames(*input_args: str, width: int, height: int, fps: float | None = None) -> np.ndarray:
    """入力オプションを受け取り、width x height に縮小したグレースケールのフレーム列 (n, height, width) を返す。

    fps を渡すと、フレーム i が時刻 i / fps の絵になるようにそろえる (落ちたコマは前の絵で埋める)。
    間隔が一定でない動画にだけ使う。一定の動画では要らず、末尾の扱いの違いで 1 枚増えることがある。
    """
    # accurate_rnd が無いと、x86_64 の高速な変換で黒が 0 ではなく 7 前後になり、
    # 黒・背景・空カードを輝度で見分けるしきい値が CPU によって効かなくなる
    scale = f"scale={width}:{height}:flags=bicubic+accurate_rnd,format=gray"
    if fps is not None:
        # eof_action=pass が無いと、最後の 1 枚が落ちることがある
        scale = f"fps={fps:.6f}:start_time=0:eof_action=pass,{scale}"
    raw = run(*input_args, "-vf", scale, "-f", "rawvideo", "-")
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, height, width)
