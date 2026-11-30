import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from src import tracing
from src.config import Settings


def test_real_http_otlp_delivery_and_parent_context(tmp_path):
    received=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path,self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200); self.end_headers()
        def log_message(self,*args): pass
    server=HTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    settings=Settings(workspace=tmp_path,_env_file=None,otel_endpoint=f'http://127.0.0.1:{server.server_port}')
    parent='0123456789abcdef0123456789abcdef'
    try:
        with tracing.current_span(settings,'task.execute',carrier={'traceparent':f'00-{parent}-0123456789abcdef-01'}) as span:
            assert span.trace_id==parent
            span.set(task_id='synthetic-task')
        tracing.flush()
        assert received and received[0][0]=='/v1/traces'
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
        parsed=ExportTraceServiceRequest.FromString(received[0][1])
        spans=parsed.resource_spans[0].scope_spans[0].spans
        assert any(s.name=='task.execute' and s.trace_id.hex()==parent for s in spans)
    finally:
        tracing.shutdown();server.shutdown();server.server_close();thread.join(timeout=2)
