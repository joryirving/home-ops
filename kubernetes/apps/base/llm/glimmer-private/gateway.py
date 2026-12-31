from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, web

ALIAS = 'glimmer-private'
ENGINE = 'http://muse-glimmer-1-5.llm.svc.cluster.local:8080/v1/chat/completions'
PROMPT = Path(__file__).with_name('system.txt').read_text().strip()


async def models(request):
    return web.json_response({'object': 'list', 'data': [
        {'id': ALIAS, 'object': 'model', 'owned_by': 'local'}
    ]})


def prepare(data):
    if not isinstance(data, dict) or data.get('model') != ALIAS:
        raise web.HTTPBadRequest()
    messages = data.get('messages')
    if not isinstance(messages, list) or not messages or data.get('tools'):
        raise web.HTTPBadRequest()
    system = [PROMPT]
    turns = []
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get('content'), str):
            raise web.HTTPBadRequest(text='This profile accepts text only.')
        role = message.get('role')
        if role == 'system' and not turns:
            system.append(message['content'])
        elif role in ('user', 'assistant'):
            turns.append({'role': role, 'content': message['content']})
        else:
            raise web.HTTPBadRequest()
    limit = data.get('max_completion_tokens', data.get('max_tokens', 16384))
    if not turns or type(limit) is not int or limit < 1:
        raise web.HTTPBadRequest()
    return {
        'model': 'muse-glimmer-1-5',
        'messages': [{'role': 'system', 'content': '\n\n'.join(system)}, *turns],
        'temperature': data.get('temperature', 1.0),
        'top_p': data.get('top_p', 0.95), 'top_k': 64,
        'max_tokens': min(limit, 16384), 'stream': data.get('stream') is True,
    }


async def chat(request):
    try:
        payload = prepare(await request.json())
    except ValueError:
        raise web.HTTPBadRequest() from None
    timeout = ClientTimeout(total=1800, connect=10)
    async with ClientSession(timeout=timeout) as client:
        try:
            async with client.post(ENGINE, json=payload, allow_redirects=False) as upstream:
                if upstream.status != 200:
                    raise web.HTTPBadGateway(text='Local generation failed.')
                response = web.StreamResponse(headers={
                    'Content-Type': upstream.headers['Content-Type'], 'Cache-Control': 'no-store',
                })
                await response.prepare(request)
                async for chunk in upstream.content.iter_any():
                    await response.write(chunk)
                return response
        except (ClientError, TimeoutError):
            raise web.HTTPBadGateway(text='Local generation unavailable.') from None


def application():
    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_get('/v1/models', models)
    app.router.add_post('/v1/chat/completions', chat)
    return app


if __name__ == '__main__':
    web.run_app(application(), host='127.0.0.1', port=8090, access_log=None, handler_cancellation=True)
