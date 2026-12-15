"""Aggregate business model contracts without changing existing provider catalogs."""
from copy import deepcopy
from .rh_catalog import MODELS as RH_MODELS, OPERATIONS
from .mixtoken_catalog import MODELS as MT_MODELS
MODELS = {**RH_MODELS, **MT_MODELS}
def public_models():
    return [{k: deepcopy(v) for k,v in model.items() if k not in ("endpoint", "nodes", "api_origin")}
            for model in MODELS.values()]
