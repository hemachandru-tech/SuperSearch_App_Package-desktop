"""
Hardware auto-selection: use the GPU when this computer has a usable one, otherwise use
every CPU core.  Nothing to configure -- the models ask this module which device to use.

  Face recognition (ONNX Runtime) : NVIDIA CUDA  >  Apple CoreML (GPU / Neural Engine)  >  CPU
  Jersey type (PyTorch)           : NVIDIA CUDA  >  Apple Metal (MPS)                   >  CPU
  Speech to text (CTranslate2)    : NVIDIA CUDA  >  CPU (all cores)   [no Apple GPU support]

Every GPU choice is only a preference: each caller falls back to the CPU if the GPU path
fails to start.  Optional override in .env:   DEVICE=auto (default) | cpu
"""
import os
import platform
import subprocess
import sys
import threading

_lock = threading.Lock()
_info = None


def cpu_cores():
    """All logical cores this computer has."""
    return os.cpu_count() or 4


def _chip_name():
    try:
        if sys.platform == "darwin":
            return subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"],
                                           text=True, timeout=3).strip()
        if sys.platform == "win32":
            return platform.processor() or "CPU"
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine() or "CPU"


def _detect():
    cores = cpu_cores()
    chip = _chip_name()
    force_cpu = os.getenv("DEVICE", "auto").strip().lower() == "cpu"

    onnx_providers, onnx_gpu = ["CPUExecutionProvider"], None
    try:
        import onnxruntime as ort
        avail = ort.get_available_providers()
        if not force_cpu and "CUDAExecutionProvider" in avail:
            onnx_providers, onnx_gpu = ["CUDAExecutionProvider", "CPUExecutionProvider"], "NVIDIA GPU (CUDA)"
        elif not force_cpu and "CoreMLExecutionProvider" in avail and sys.platform == "darwin":
            onnx_providers, onnx_gpu = ["CoreMLExecutionProvider", "CPUExecutionProvider"], "Apple GPU (CoreML)"
    except Exception:
        pass

    torch_device, torch_gpu, gpu_name = "cpu", None, ""
    try:
        import torch
        if not force_cpu and torch.cuda.is_available():
            torch_device, torch_gpu = "cuda", "NVIDIA GPU (CUDA)"
            gpu_name = torch.cuda.get_device_name(0)
        elif not force_cpu and getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            torch_device, torch_gpu, gpu_name = "mps", "Apple GPU (Metal)", chip
        torch.set_num_threads(cores)          # CPU path: use every core
    except Exception:
        pass

    whisper = {"device": "cpu", "compute_type": "int8", "cpu_threads": cores}
    try:
        import ctranslate2
        if not force_cpu and ctranslate2.get_cuda_device_count() > 0:
            whisper = {"device": "cuda", "compute_type": "float16", "cpu_threads": cores}
    except Exception:
        pass

    gpu = torch_gpu or onnx_gpu
    if not gpu_name and gpu:
        gpu_name = chip
    if gpu:
        label = f"{gpu}: {gpu_name} + {cores} CPU cores"
    else:
        label = f"CPU only: {chip}, all {cores} cores"
    return {
        "gpu": gpu, "gpu_name": gpu_name, "chip": chip, "cpu_cores": cores,
        "onnx_providers": onnx_providers, "torch_device": torch_device, "whisper": whisper,
        "label": label,
        "detail": (f"faces: {'GPU' if onnx_gpu else 'CPU'}, jersey: {torch_device.upper()}, "
                   f"speech: {whisper['device'].upper()}, CPU threads: {cores}"),
    }


def info():
    """Detect once, then reuse."""
    global _info
    if _info is None:
        with _lock:
            if _info is None:
                _info = _detect()
    return _info


def label():
    return info()["label"]


def cached_label():
    """The label if detection already ran, else None (never blocks, never imports torch)."""
    return _info["label"] if _info else None


def start_background_detect():
    """Detect in a background thread so the UI can show the device without waiting."""
    threading.Thread(target=info, name="hardware-detect", daemon=True).start()
