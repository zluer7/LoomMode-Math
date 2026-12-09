"""Public bibliography, versioned articles and pinned Lean source."""
from functools import lru_cache
from gzip import GzipFile
import hashlib
from html.parser import HTMLParser
from io import BytesIO
import json
import re
import tarfile
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

from loommode.codex.errors import ErrorCategory, LoomModeError
from loommode.workflow.errors import WorkflowError


SEARCH_TOOL = 'loommode_search_public_math'
READ_TOOL = 'loommode_read_arxiv'
LEAN_SOURCE_TOOL = 'loommode_read_lean_source'
RESEARCH_TOOLS = frozenset((SEARCH_TOOL, READ_TOOL, LEAN_SOURCE_TOOL))
_ARXIV = re.compile(r'[0-9]{4}\.[0-9]{4,5}v[1-9][0-9]{0,3}')
_ARXIV_ENTRY = re.compile(r'https?://arxiv\.org/abs/(' + _ARXIV.pattern + r')')
_ATOM = {'atom': 'http://www.w3.org/2005/Atom', 'arxiv': 'http://arxiv.org/schemas/atom'}
LEAN_REPOSITORIES = {'lean4': 'leanprover/lean4', 'mathlib4': 'leanprover-community/mathlib4'}
_COMMIT = re.compile(r'[0-9a-f]{40}')
_RELEASE = re.compile(r'v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}')
_SOURCE_PATH = re.compile(r'(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_.-]*\.(?:lean|md|rst)')
_TEX_PATH = re.compile(r'(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_.-]*\.tex')
_CHUNK = 10_000


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get(url, *, accept, limit):
    req = Request(url, headers={'Accept': accept, 'User-Agent': 'LoomMode-Math public research'})
    with build_opener(_NoRedirect()).open(req, timeout=12) as reply:
        if reply.status != 200 or reply.geturl() != url or reply.headers.get_content_type() != accept:
            raise ValueError('unexpected source response')
        raw = reply.read(limit + 1)
        if len(raw) > limit:
            raise ValueError('source exceeds the bounded response size')
    return raw


class _ArticleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.article = 0
        self.skipped = []

    def handle_starttag(self, tag, attrs):
        if tag == 'article':
            self.article += 1
        elif self.article and tag in {'math', 'script', 'style'}:
            if tag == 'math' and not self.skipped:
                text = dict(attrs).get('alttext')
                if text:
                    self.parts.append(text)
            self.skipped.append(tag)

    def handle_endtag(self, tag):
        if self.skipped and self.skipped[-1] == tag:
            self.skipped.pop()
        elif tag == 'article':
            self.article = max(self.article - 1, 0)

    def handle_data(self, data):
        if self.article and not self.skipped and data.strip():
            self.parts.append(data.strip())


def _read_lean_source(arguments):
    repository, commit, release = (arguments.get(key) for key in ('repository', 'commit', 'release'))
    path, offset = arguments.get('path'), arguments.get('offset', 0)
    fixed_commit = 'commit' in arguments and isinstance(commit, str) and _COMMIT.fullmatch(commit)
    fixed_release = 'release' in arguments and isinstance(release, str) and _RELEASE.fullmatch(release)
    if (set(arguments) - {'repository', 'commit', 'release', 'path', 'offset'}
            or not isinstance(repository, str) or repository not in LEAN_REPOSITORIES
            or not ((fixed_commit and 'release' not in arguments) or (fixed_release and 'commit' not in arguments))
            or not isinstance(path, str) or len(path) > 240 or not _SOURCE_PATH.fullmatch(path)
            or type(offset) is not int or not 0 <= offset <= 1_000_000):
        raise LoomModeError(ErrorCategory.TOOL_PERMISSION_ERROR,
                            'a public Lean repository, full commit or numbered release, and source path are required')
    repo = LEAN_REPOSITORIES[repository]
    source = {'level': 'PINNED_LEAN_SOURCE', 'repository': repository, 'path': path}
    try:
        if fixed_release:
            lookup = f'https://api.github.com/repos/{repo}/commits/{release}'
            source.update(release=release, release_lookup=lookup)
            reference = _get(lookup, accept='application/json', limit=4_000_000)
            commit = json.loads(reference)['sha']
            if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
                raise ValueError('the release did not resolve to a full commit')
            source['release_receipt_sha256'] = hashlib.sha256(reference).hexdigest()
        url = f'https://raw.githubusercontent.com/{repo}/{commit}/{path}'
        source.update(source=url, commit=commit)
        raw = _get(url, accept='text/plain', limit=1_000_000)
        content = raw.decode('utf-8')
        if offset >= len(content):
            raise ValueError('source text or requested offset is unavailable')
        end = min(offset + _CHUNK, len(content))
        return {**source, 'status': 'OK', 'sha256': hashlib.sha256(raw).hexdigest(),
                'offset': offset, 'text': content[offset:end],
                'next_offset': end if end < len(content) else None}
    except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError):
        return {**source, 'status': 'UNAVAILABLE'}


def _get_arxiv_catalog(url):
    from loommode.host.ownership import WorkspaceLease, _check_namespace, _runtime_base

    namespace = _runtime_base()
    _check_namespace(namespace)
    namespace.mkdir(mode=0o700, exist_ok=True)
    _check_namespace(namespace)
    lease = WorkspaceLease(namespace)
    if not lease.acquire():
        raise ValueError('the arXiv catalog is busy')
    try:
        return _get(url, accept='application/atom+xml', limit=256_000)
    finally:
        try:
            sleep(3)  # Keep the per-user slot across the service's query interval.
        finally:
            lease.release()


def _search_arxiv(query):
    phrase = ' '.join(re.findall(r'[^\W_]+', query))
    if len(phrase) < 2:
        raise LoomModeError(ErrorCategory.TOOL_PERMISSION_ERROR, 'public catalog query needs words')
    url = 'https://export.arxiv.org/api/query?' + urlencode({
        'search_query': f'all:"{phrase}"', 'start': 0, 'max_results': 6})
    result = {'level': 'BIBLIOGRAPHY', 'catalog': 'arxiv', 'source': url}
    try:
        raw = _get_arxiv_catalog(url)
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('external or synthesized Atom entities are unavailable')
        feed = ElementTree.fromstring(raw)
        if feed.tag != f'{{{_ATOM["atom"]}}}feed':
            raise ValueError('expected the public Atom feed')
        items = []
        for entry in feed.findall('atom:entry', _ATOM):
            identity = _ARXIV_ENTRY.fullmatch(entry.findtext('atom:id', '', _ATOM))
            if identity:
                version = identity[1]
                items.append({'version': version, 'source': f'https://arxiv.org/abs/{version}',
                              'title': ' '.join(entry.findtext('atom:title', '', _ATOM).split()),
                              'doi': entry.findtext('arxiv:doi', None, _ATOM)})
        return {**result, 'status': 'OK', 'sha256': hashlib.sha256(raw).hexdigest(), 'items': items}
    except (HTTPError, URLError, OSError, ValueError, ElementTree.ParseError, WorkflowError):
        return {**result, 'status': 'UNAVAILABLE'}


def _read_arxiv_latex(version, file, offset):
    url = 'https://arxiv.org/src/' + version
    result = {'level': 'ARTICLE_LATEX', 'source': url, 'version': version, 'file': file}
    try:
        raw = _get(url, accept='application/gzip', limit=8_000_000)
        with GzipFile(fileobj=BytesIO(raw)) as stream:
            expanded = stream.read(16_000_001)
        if len(expanded) > 16_000_000:
            raise ValueError('expanded source exceeds the readable bound')
        try:
            archive = tarfile.open(fileobj=BytesIO(expanded), mode='r:')
        except tarfile.ReadError:
            if not re.search(rb'\\document(?:class|style)\b', expanded[:32_000]):
                raise ValueError('source is not a recognizable TeX document or archive') from None
            files = {'article.tex': expanded}
        else:
            files = {}
            with archive:
                for count, member in enumerate(archive, 1):
                    if count > 128:
                        raise ValueError('source archive contains too many entries')
                    name = member.name.removeprefix('./')
                    if member.isfile() and _TEX_PATH.fullmatch(name):
                        if name in files or member.size > 1_000_000:
                            raise ValueError('ambiguous or oversized TeX document')
                        with archive.extractfile(member) as stream:
                            files[name] = stream.read()
        if not files:
            raise ValueError('no readable TeX documents')
        result['sha256'] = hashlib.sha256(raw).hexdigest()
        if file is None:
            return {**result, 'level': 'ARTICLE_LATEX_INDEX', 'status': 'OK', 'files': sorted(files)}
        selected = files[file]
        text = selected.decode('utf-8')
        if offset >= len(text):
            raise ValueError('requested LaTeX offset is unavailable')
        end = min(offset + _CHUNK, len(text))
        return {**result, 'status': 'OK', 'file_sha256': hashlib.sha256(selected).hexdigest(),
                'offset': offset, 'text': text[offset:end], 'next_offset': end if end < len(text) else None}
    except (HTTPError, URLError, OSError, EOFError, ValueError, KeyError, tarfile.TarError):
        return {**result, 'status': 'UNAVAILABLE'}


@lru_cache(maxsize=4)
def _versioned_article_html(version):
    raw = _get('https://arxiv.org/html/' + version, accept='text/html', limit=5_000_000)
    parsed = _ArticleText()
    parsed.feed(raw.decode('utf-8'))
    parsed.close()
    text = ' '.join(' '.join(parsed.parts).split())
    if version.encode() not in raw or not text:
        raise ValueError('the versioned article is unavailable')
    return hashlib.sha256(raw).hexdigest(), text


def public_research(operation, arguments):
    if operation == LEAN_SOURCE_TOOL:
        return _read_lean_source(arguments)
    if operation == SEARCH_TOOL:
        query, catalog = arguments.get('query'), arguments.get('catalog', 'crossref')
        if (set(arguments) - {'query', 'catalog'} or not isinstance(query, str)
                or not 2 <= len(query.strip()) <= 240 or catalog not in ('crossref', 'arxiv')):
            raise LoomModeError(ErrorCategory.TOOL_PERMISSION_ERROR, 'a bounded public bibliography query is required')
        if catalog == 'arxiv':
            return _search_arxiv(query)
        url = 'https://api.crossref.org/works?' + urlencode({
            'query.bibliographic': query.strip(), 'rows': 6, 'select': 'DOI,title,published,type'})
        try:
            raw = _get(url, accept='application/json', limit=256_000)
            items = json.loads(raw)['message']['items']
            return {'status': 'OK', 'level': 'BIBLIOGRAPHY', 'source': url,
                    'sha256': hashlib.sha256(raw).hexdigest(), 'items': items}
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError):
            return {'status': 'UNAVAILABLE', 'level': 'BIBLIOGRAPHY', 'source': url}

    version, offset = arguments.get('version'), arguments.get('offset', 0)
    source_format, file = arguments.get('format', 'html'), arguments.get('file')
    length = arguments.get('length', _CHUNK)
    if (operation != READ_TOOL or not set(arguments).issubset({'version', 'offset', 'format', 'file', 'length'})
            or not isinstance(version, str) or not _ARXIV.fullmatch(version)
            or source_format not in ('html', 'latex')
            or type(length) is not int or not 1 <= length <= 20_000
            or 'length' in arguments and source_format != 'html'
            or 'file' in arguments and (source_format != 'latex' or not isinstance(file, str)
                                        or len(file) > 240 or not _TEX_PATH.fullmatch(file))
            or source_format == 'latex' and file is None and offset != 0
            or type(offset) is not int or not 0 <= offset <= 5_000_000):
        raise LoomModeError(ErrorCategory.TOOL_PERMISSION_ERROR, 'an explicit versioned arXiv id and valid text offset are required')
    if source_format == 'latex':
        return _read_arxiv_latex(version, file, offset)
    url = 'https://arxiv.org/html/' + version
    try:
        digest, text = _versioned_article_html(version)
        if offset >= len(text):
            raise ValueError('the requested article text is unavailable')
        end = min(offset + length, len(text))
        return {'status': 'OK', 'level': 'ARTICLE_TEXT', 'source': url, 'version': version,
                'sha256': digest, 'offset': offset, 'text': text[offset:end], 'text_length': len(text),
                'next_offset': end if end < len(text) else None}
    except (HTTPError, URLError, OSError, ValueError):
        return {'status': 'UNAVAILABLE', 'level': 'ARTICLE_TEXT', 'source': url, 'version': version}
