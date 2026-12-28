"""Picks what the models run on."""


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
