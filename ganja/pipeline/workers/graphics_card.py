"""Picks what the models run on, and how they share its memory."""

import os
from importlib.metadata import version


def share_memory() -> None:
    """Let the workers hand graphics memory back between songs, so that they fit
    one card together. For before PyTorch starts CUDA.

    Not on AMD, whose PyTorch now and then garbles what it copies to the card
    this way: measured on an RX 9070, 16 of 400 loads of the Whisper model, and
    none of 400 without. The model then hears next to nothing.
    """
    if "rocm" not in version("torch"):
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")


def pick_device(torch):
    """Make the computer's strongest graphics card PyTorch's own choice, and return it.

    A processor's built-in graphics can be listed before the card, and AMD's
    PyTorch for Windows is installed for the card alone: it crashes on anything else.
    """
    if not torch.cuda.is_available():
        return torch.device("cpu")
    torch.cuda.set_device(
        max(
            range(torch.cuda.device_count()),
            key=lambda i: torch.cuda.get_device_properties(i).multi_processor_count,
        )
    )
    return torch.device("cuda")
