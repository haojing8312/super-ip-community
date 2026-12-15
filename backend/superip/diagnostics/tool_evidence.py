"""Observe MCP tool boundaries independently of the model's stdout protocol."""
import functools
import inspect
import uuid

from .agent_evidence import AgentEvidence


def instrument_tools(server, directory):
    trace = AgentEvidence(directory, provider='mcp', kind='tool')
    # A tool server is evidence of execution, never an additional model attempt.
    trace.value['initialized'] = True
    trace.save()
    register = server.tool

    def tool(*args, **kwargs):
        decorator = register(*args, **kwargs)
        def wrap(fn):
            name = fn.__name__
            trace.value['available_tools'].append(name)
            trace.save()
            def begin():
                key = uuid.uuid4().hex
                trace.feed({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': key, 'name': name}]}})
                return key
            def end(key, error=None, result=None):
                content = type(error).__name__ + ': ' + str(error) if error else ''
                result_error = getattr(result, 'isError', False) is True
                if result_error:
                    content = '\n'.join(getattr(c, 'text', '')[:4000] for c in getattr(result, 'content', [])[:8])
                trace.feed({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': key,
                    'is_error': error is not None or result_error, 'content': content}]}})
            if inspect.iscoroutinefunction(fn):
                @functools.wraps(fn)
                async def observed(*a, **kw):
                    key = begin()
                    try:
                        result = await fn(*a, **kw)
                    except BaseException as exc:
                        end(key, exc)
                        raise
                    end(key, result=result)
                    return result
            else:
                @functools.wraps(fn)
                def observed(*a, **kw):
                    key = begin()
                    try:
                        result = fn(*a, **kw)
                    except BaseException as exc:
                        end(key, exc)
                        raise
                    end(key, result=result)
                    return result
            return decorator(observed)
        return wrap
    server.tool = tool
    return trace
