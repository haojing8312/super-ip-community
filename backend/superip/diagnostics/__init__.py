"""Local, bounded diagnostics. Importing this package never starts the application."""

__all__ = ["DiagnosticBundle", "BundleError"]


def __getattr__(name):
    if name in __all__:
        from .bundle import DiagnosticBundle, BundleError
        return {'DiagnosticBundle': DiagnosticBundle, 'BundleError': BundleError}[name]
    raise AttributeError(name)
