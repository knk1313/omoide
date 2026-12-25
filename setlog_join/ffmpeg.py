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


def gray_frames(*input_args: str, width: int, height: int) -> np.ndarray:
    """入力オプションを受け取り、width x height に縮小したグレースケールのフレーム列 (n, height, width) を返す。"""
    # accurate_rnd が無いと、x86_64 の高速な変換で黒が 0 ではなく 7 前後になり、
    # 黒・背景・空カードを輝度で見分けるしきい値が CPU によって効かなくなる
    scale = f"scale={width}:{height}:flags=bicubic+accurate_rnd,format=gray"
    raw = run(*input_args, "-vf", scale, "-f", "rawvideo", "-")
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, height, width)
