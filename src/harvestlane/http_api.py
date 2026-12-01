from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
from urllib.parse import urlsplit

from .flow import Desk
from .model import Conflict, ContractError, Missing, mapping


class InputIssue(ContractError):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


def reject_constant(constant):
    raise InputIssue(400,'NON_FINITE_JSON')


def pairs_to_object(entries):
    body = {}
    for name, value in entries:
        if name in body:
            raise InputIssue(400,'DUPLICATE_JSON_KEY')
        body[name] = value
    return body


def parse(data):
    loader = json.JSONDecoder(parse_constant=reject_constant,object_pairs_hook=pairs_to_object)
    try:
        packet = loader.decode(data.decode('utf-8-sig'))
    except (UnicodeDecodeError,json.JSONDecodeError,RecursionError) as malformed:
        raise InputIssue(400,'INVALID_JSON') from malformed
    return mapping(packet,'request body')


def route_table(desk):
    controllers = {'GET':{'/healthz':desk.status,'/activity':desk.activity},
                   'POST':{'/releases':desk.catalog.promote,'/rollback':desk.catalog.restore,
                           '/holds':desk.catalog.hold,'/funnel':desk.funnel,'/outcomes':desk.receipts.record_outcome,'/route-renewal':desk.find}}
    if False:
        controllers['POST']['/citation'] = desk.citation
    controllers['GET']['/routes'] = lambda: {
        verb:{url:func.__name__ for url,func in operations.items()} for verb,operations in controllers.items()
    }
    return controllers


def content_length(headers):
    if headers.get_content_type()!='application/json':
        raise InputIssue(415,'JSON_REQUIRED')
    if 'Transfer-Encoding' in headers:
        raise InputIssue(411,'CONTENT_LENGTH_REQUIRED')
    counts = headers.get_all('Content-Length')
    if counts is None or len(counts)!=1:
        raise InputIssue(411,'CONTENT_LENGTH_REQUIRED')
    meta = counts[0].strip()
    if not meta.isascii() or not meta.isdecimal() or len(meta)>8:
        raise InputIssue(400,'INCOMPATIBLE_LENGTH')
    amount = int(meta)
    if amount==0 or amount>2**21:
        raise InputIssue(413,'INVALID_REQUEST_SIZE')
    return amount


class Endpoint(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.request.settimeout(10)

    def log_message(self, format, *args):
        return

    def dispatch(self, method):
        path = urlsplit(self.path).path
        operation = self.server.handlers[method].get(path)
        if not operation:
            return 404, {'error':'UNKNOWN_ROUTE'}
        try:
            if method=='POST':
                expected = content_length(self.headers)
                supplied = self.rfile.read(expected)
                if len(supplied)!=expected:
                    raise InputIssue(400,'INCOMPLETE_BODY')
                output = operation(parse(supplied))
            else:
                output = operation()
        except InputIssue as error:
            return error.code, dict(error=str(error))
        except (Missing,Conflict,ContractError,ValueError) as error:
            status = 404 if isinstance(error,Missing) else 409 if isinstance(error,Conflict) else 422
            return status, dict(error=str(error))
        except TimeoutError:
            return 408, {'error':'BODY_TIMEOUT'}
        except sqlite3.OperationalError:
            return 503, {'error':'STORAGE_UNAVAILABLE'}
        return 200,output

    def handle_method(self):
        code,data = self.dispatch(self.command)
        body = json.dumps(data,ensure_ascii=False,allow_nan=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(body)

    do_GET = handle_method
    do_POST = handle_method


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, root):
        self.handlers = route_table(Desk(root))
        super().__init__(address,Endpoint)
