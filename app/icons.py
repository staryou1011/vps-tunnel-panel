"""Programmatic generation of high-DPI application icon and status tray icons."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw

StatusKind = Literal["connected", "connecting", "disconnected", "warning", "error"]

STATUS_COLORS: dict[StatusKind, tuple[int, int, int, int]] = {
    "connected": (34, 197, 94, 255),      # Emerald green
    "connecting": (245, 158, 11, 255),    # Amber
    "disconnected": (113, 113, 122, 255), # Zinc gray
    "warning": (249, 115, 22, 255),       # Orange
    "error": (239, 68, 68, 255),          # Red
}


def render_app_icon(size: int = 256, status: StatusKind | None = None) -> Image.Image:
    """Render a crisp dark-glass shield/tunnel emblem at `size` x `size` with optional status badge."""
    scale = 4
    canvas_size = size * scale
    img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(canvas_size * 0.06)
    radius = int(canvas_size * 0.24)

    # Outer dark rounded tile
    draw.rounded_rectangle(
        [pad, pad, canvas_size - pad, canvas_size - pad],
        radius=radius,
        fill=(15, 19, 28, 255),
        outline=(56, 72, 102, 255),
        width=max(2, scale * 2),
    )

    # Inner subtle highlight frame
    inner_pad = pad + int(canvas_size * 0.045)
    draw.rounded_rectangle(
        [inner_pad, inner_pad, canvas_size - inner_pad, canvas_size - inner_pad],
        radius=int(radius * 0.82),
        fill=(21, 27, 40, 255),
        outline=(99, 132, 255, 75),
        width=max(1, scale),
    )

    # Tunnel glyph: stylized dual parallel direct-channel arcs + nodes (VPS -> Local)
    cx = canvas_size // 2
    cy = canvas_size // 2
    ring_r = int(canvas_size * 0.27)

    # Subtle glowing ring
    draw.ellipse(
        [cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r],
        outline=(56, 189, 248, 235),
        width=max(4, int(canvas_size * 0.048)),
    )

    # Inner accent arc / bridge bar
    bar_w = int(canvas_size * 0.34)
    bar_h = max(4, int(canvas_size * 0.046))
    draw.rounded_rectangle(
        [cx - bar_w // 2, cy - bar_h // 2, cx + bar_w // 2, cy + bar_h // 2],
        radius=bar_h // 2,
        fill=(96, 165, 250, 255),
    )

    # Left and right endpoint nodes (Local <-> VPS)
    node_r = int(canvas_size * 0.075)
    left_x = cx - int(canvas_size * 0.17)
    right_x = cx + int(canvas_size * 0.17)
    draw.ellipse(
        [left_x - node_r, cy - node_r, left_x + node_r, cy + node_r],
        fill=(226, 232, 240, 255),
    )
    draw.ellipse(
        [right_x - node_r, cy - node_r, right_x + node_r, cy + node_r],
        fill=(52, 211, 153, 255),
    )

    # Optional status dot in bottom-right corner (used for tray icon)
    if status is not None:
        dot_color = STATUS_COLORS.get(status, STATUS_COLORS["disconnected"])
        dot_r = int(canvas_size * 0.17)
        ring_pad = int(canvas_size * 0.04)
        dx = canvas_size - pad - dot_r + int(canvas_size * 0.02)
        dy = canvas_size - pad - dot_r + int(canvas_size * 0.02)
        draw.ellipse(
            [dx - dot_r - ring_pad, dy - dot_r - ring_pad, dx + dot_r + ring_pad, dy + dot_r + ring_pad],
            fill=(11, 13, 18, 255),
        )
        draw.ellipse(
            [dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r],
            fill=dot_color,
        )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def save_ico(output_path: Path) -> Path:
    """Save multi-resolution Windows .ico file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    base = render_app_icon(256, status=None)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    base.save(output_path, format="ICO", sizes=sizes)
    return output_path
