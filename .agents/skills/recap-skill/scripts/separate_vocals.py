"""Vocal Removal (Instrumental/BGM Extraction) using UVR MDX-Net ONNX Runtime.

Removes spoken original vocals while preserving background music and SFX,
requiring only numpy + onnxruntime + ffmpeg (no PyTorch needed).
Streams chunk-by-chunk so even 2+ hour videos use minimal RAM.
"""

from __future__ import annotations

import argparse
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np  # type: ignore

from _media_utils import find_ffmpeg, run_cmd

MODEL_URL = (
    "https://github.com/TRvlvr/model_repo/releases/download/"
    "all_public_uvr_models/UVR-MDX-NET-Inst_HQ_3.onnx"
)
MODEL_FILENAME = "UVR-MDX-NET-Inst_HQ_3.onnx"

# Exact UVR-MDX-NET-Inst_HQ_3 parameters
SR = 44100
N_FFT = 6144
HOP = 1024
DIM_F = 3072
DIM_T = 256
COMPENSATE = 1.03


def ensure_model(model_path: Path) -> Path:
    if model_path.exists() and model_path.stat().st_size > 10_000_000:
        return model_path
    model_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[VocalRemoval] Downloading {MODEL_FILENAME}...", flush=True)
    urllib.request.urlretrieve(MODEL_URL, str(model_path))
    return model_path


def _stft_channel(x: np.ndarray, window: np.ndarray) -> np.ndarray:
    """Centered STFT matching torch.stft(..., center=True, return_complex=True)."""
    pad = N_FFT // 2
    xp = np.pad(x, (pad, pad), mode="reflect")
    n_frames = 1 + (len(xp) - N_FFT) // HOP
    stride = xp.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        xp, shape=(n_frames, N_FFT), strides=(HOP * stride, stride)
    )
    windowed = frames * window[None, :]
    spec = np.fft.rfft(windowed, axis=1).T  # (N_FFT//2 + 1, n_frames)
    return spec[:DIM_F, :]  # Drop Nyquist bin -> (3072, n_frames)


def _istft_channel(spec_trunc: np.ndarray, window: np.ndarray, target_len: int) -> np.ndarray:
    """Centered iSTFT matching torch.istft(..., center=True)."""
    n_frames = spec_trunc.shape[1]
    full_spec = np.zeros((N_FFT // 2 + 1, n_frames), dtype=np.complex64)
    full_spec[:DIM_F, :] = spec_trunc
    frames = np.fft.irfft(full_spec, n=N_FFT, axis=0).T  # (n_frames, N_FFT)

    out_len = N_FFT + HOP * (n_frames - 1)
    y = np.zeros(out_len, dtype=np.float64)
    win_sq = np.zeros(out_len, dtype=np.float64)
    w = window.astype(np.float64)
    w2 = w * w
    for i in range(n_frames):
        pos = i * HOP
        y[pos : pos + N_FFT] += frames[i] * w
        win_sq[pos : pos + N_FFT] += w2

    nonzero = win_sq > 1e-8
    y[nonzero] /= win_sq[nonzero]
    pad = N_FFT // 2
    y = y[pad : pad + target_len]
    return y.astype(np.float32)


def _read_wav_window(wf: wave.Wave_read, start_frame: int, num_frames: int, total_frames: int) -> np.ndarray:
    """Read a stereo float32 slice [start_frame, start_frame + num_frames) with zero padding outside bounds."""
    out = np.zeros((2, num_frames), dtype=np.float32)
    read_start = max(0, start_frame)
    read_end = min(total_frames, start_frame + num_frames)
    if read_end <= read_start:
        return out
    wf.setpos(read_start)
    raw = wf.readframes(read_end - read_start)
    seg = np.frombuffer(raw, dtype=np.int16).astype(np.float32).reshape(-1, 2) / 32768.0
    dst_start = read_start - start_frame
    out[:, dst_start : dst_start + len(seg)] = seg.T
    return out


def separate_instrumental(media_path: Path, out_inst_wav: Path, model_path: Path) -> None:
    import onnxruntime as ort  # type: ignore

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found.")

    ensure_model(model_path)

    window = np.hanning(N_FFT + 1)[:-1].astype(np.float32)
    chunk_size = HOP * (DIM_T - 1)  # 261,120 samples (~5.92s)
    trim = N_FFT // 2               # 3,072 samples overlap margin on each side
    gen_size = chunk_size - 2 * trim

    session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    in_name = session.get_inputs()[0].name
    out_name = session.get_outputs()[0].name

    out_inst_wav.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    with tempfile.TemporaryDirectory() as tmp:
        in_wav = Path(tmp) / "in44k.wav"
        run_cmd(
            [
                ffmpeg,
                "-y",
                "-i",
                str(media_path),
                "-vn",
                "-acodec",
                "pcm_s16le",
                "-ar",
                str(SR),
                "-ac",
                "2",
                str(in_wav),
            ]
        )

        with wave.open(str(in_wav), "rb") as wf_in, wave.open(str(out_inst_wav), "wb") as wf_out:
            n_samples = wf_in.getnframes()
            wf_out.setnchannels(2)
            wf_out.setsampwidth(2)
            wf_out.setframerate(SR)

            total_chunks = int(np.ceil(n_samples / float(gen_size)))
            pos = 0
            chunk_idx = 0

            while pos < n_samples:
                chunk_idx += 1
                chunk = _read_wav_window(wf_in, pos - trim, chunk_size, n_samples)

                spec_l = _stft_channel(chunk[0], window)
                spec_r = _stft_channel(chunk[1], window)

                if spec_l.shape[1] < DIM_T:
                    pad_t = DIM_T - spec_l.shape[1]
                    spec_l = np.pad(spec_l, ((0, 0), (0, pad_t)))
                    spec_r = np.pad(spec_r, ((0, 0), (0, pad_t)))
                else:
                    spec_l = spec_l[:, :DIM_T]
                    spec_r = spec_r[:, :DIM_T]

                inp = np.stack(
                    [spec_l.real, spec_l.imag, spec_r.real, spec_r.imag], axis=0
                )[None, :, :, :].astype(np.float32)

                pred = session.run([out_name], {in_name: inp})[0][0]  # (4, 3072, 256)
                pred_l = pred[0] + 1j * pred[1]
                pred_r = pred[2] + 1j * pred[3]

                rec_l = _istft_channel(pred_l, window, chunk_size)
                rec_r = _istft_channel(pred_r, window, chunk_size)
                rec = np.stack([rec_l, rec_r], axis=0) * COMPENSATE

                valid_len = min(gen_size, n_samples - pos)
                valid = rec[:, trim : trim + valid_len]
                pcm = (np.clip(valid.T, -0.98, 0.98) * 32767.0).astype(np.int16)
                wf_out.writeframes(pcm.tobytes())

                if chunk_idx == 1 or chunk_idx % 20 == 0 or chunk_idx == total_chunks:
                    elapsed = time.time() - t0
                    rate = chunk_idx / max(0.01, elapsed)
                    eta_s = (total_chunks - chunk_idx) / max(1e-6, rate)
                    print(
                        f"[VocalRemoval] Chunk {chunk_idx}/{total_chunks} "
                        f"({100.0*chunk_idx/total_chunks:.1f}%, ETA {eta_s/60.0:.1f} min)",
                        flush=True,
                    )
                pos += gen_size

    print(f"[VocalRemoval] Wrote instrumental (vocals removed, BGM preserved): {out_inst_wav}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Remove original spoken vocals while keeping background music & SFX (UVR MDX-Net ONNX)."
    )
    parser.add_argument("--input", required=True, help="Source video or audio path.")
    parser.add_argument("--out", required=True, help="Output instrumental WAV path.")
    parser.add_argument(
        "--model",
        default=str(Path(__file__).resolve().parents[4] / "models" / MODEL_FILENAME),
        help="Path to UVR-MDX-NET-Inst_HQ_3.onnx model file.",
    )
    args = parser.parse_args()

    separate_instrumental(Path(args.input), Path(args.out), Path(args.model))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
