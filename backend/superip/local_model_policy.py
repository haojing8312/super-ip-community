"""Per-process policies; never mutate the user's model or global settings."""


def child_policy(kind):
    if kind not in {'fast', 'semantic'}:
        raise ValueError('Unknown local model policy')
    return {
        'settings': {'disableAllHooks': True, 'memory': {'autoMemoryEnabled': False},
                     'alwaysThinkingEnabled': kind == 'semantic', 'reasoningEffort': 'low'},
        'environment': {'MAX_THINKING_TOKENS': '1024' if kind == 'semantic' else '0'},
        'name': kind,
    }
