class CloudError(ValueError):
    """Model contract rejection. Never interpolate the supplier's response."""

    def __init__(self, code, **kwargs):
        self.code = code
        super().__init__(code)
