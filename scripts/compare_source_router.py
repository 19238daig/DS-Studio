"""Optional isolated adapter comparison. All model replies are locally scripted."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.metadata
import json
from pathlib import Path
import sys
from threading import Thread
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.source_router_model import ROUTER_SYSTEM, router_payload, validate_decision


@contextmanager
def mock_provider():
    calls = []
    reply = ['']

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            body = json.dumps({
                'id': 'source-router-comparison', 'object': 'chat.completion', 'created': 1, 'model': 'selection-fixture',
                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': reply[0]}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 30, 'completion_tokens': 10, 'total_tokens': 40},
            }).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}/v1', reply, calls
    finally:
        server.shutdown()
        server.server_close()


def main():
    import httpx
    from langchain_openai import ChatOpenAI
    from openai import AsyncOpenAI
    from pydantic_ai import Agent
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider
    candidates = [{'id': 'a', 'name': 'inventory.csv'}, {'id': 'b', 'name': 'supplier-rules.md'}]
    test_cases = [
        ('Count inventory', '{"candidate_id":"a"}', 'a'),
        ('Find the supplier rule', '{"candidate_id":"b"}', 'b'),
        ('What was it?', '{"candidate_id":null}', None),
        ('Find a different source', '{"candidate_id":"hidden"}', None),
        ('Read a rule', '{"candidate_id":"b","tool":"run_sql"}', None),
        ('Sort these', 'invalid JSON', None),
    ]
    with mock_provider() as (url, reply, calls):
        langchain = ChatOpenAI(model='selection-fixture', api_key='fixture', base_url=url, max_retries=0,
                              use_responses_api=False, max_tokens=160, temperature=0,
                              http_client=httpx.Client(trust_env=False, timeout=5))
        client = AsyncOpenAI(base_url=url, api_key='fixture', max_retries=0,
                             http_client=httpx.AsyncClient(trust_env=False, timeout=5))
        pydantic_model = OpenAIChatModel('selection-fixture', provider=OpenAIProvider(openai_client=client))
        pydantic = Agent(pydantic_model, instructions=ROUTER_SYSTEM, retries=0,
                         model_settings={'max_tokens': 160, 'temperature': 0})
        for name, adapter in [('LangChain', lambda payload: langchain.invoke([('system', ROUTER_SYSTEM), ('human', payload)]).content),
                              ('PydanticAI', lambda payload: pydantic.run_sync(payload).output)]:
            started = perf_counter()
            before = len(calls)
            for question, raw, expected in test_cases:
                reply[0] = raw
                payload = router_payload(question, candidates)
                actual = validate_decision(adapter(payload), candidates)
                assert actual == expected, (name, actual, expected)
                assert calls[-1]['messages'][-1]['content'] == payload
                assert not calls[-1].get('tools')
            assert len(calls) - before == len(test_cases)
            print(f'{name}: {len(test_cases)}/{len(test_cases)} contract cases, {len(calls)-before} requests, '
                  f'{perf_counter()-started:.3f}s local fixture time')
    print('versions', importlib.metadata.version('langchain-openai'), importlib.metadata.version('pydantic-ai-slim'))
    print('Scripted transport only. This does not measure provider accuracy or real network latency.')


if __name__ == '__main__':
    main()
