"""Shared, pinned browser/render dependencies for native template execution."""
from .runtime_paths import component_root

def render_root():
    return component_root('video-render')
