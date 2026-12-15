"""Compatibility entry for built-in extraction proofreading."""
from .local_text_runner import run_text


def run_proofreading(config, prompt, payload, directory, **kwargs):
    return run_text(config, prompt, payload, directory, task="proofreading", **kwargs)
