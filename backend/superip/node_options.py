"""Format a preload option for Node's environment tokenizer."""

def require_option(path):
    # Node decodes backslashes inside double quotes. Keep Unicode verbatim.
    escaped = str(path).replace('\\', '\\\\').replace('"', '\\"')
    return '--require "' + escaped + '"'
