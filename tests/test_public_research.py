"""Research scope and source identity through the existing dynamic tool runtime."""
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from loommode.codex.errors import LoomModeError
from loommode.tools.public_research import LEAN_SOURCE_TOOL, READ_TOOL, SEARCH_TOOL, _versioned_article_html
from loommode.tools.runtime import BoundedToolRuntime, ToolPolicy, ToolProfile
from tests.support import make_repo


class PublicResearchTests(unittest.TestCase):
    def setUp(self):
        self.workspace = make_repo(Path(self.enterContext(tempfile.TemporaryDirectory())) / 'workspace')
        _versioned_article_html.cache_clear()
        self.addCleanup(_versioned_article_html.cache_clear)

    def runtime(self, *, enabled):
        return BoundedToolRuntime(ToolPolicy(self.workspace, ToolProfile.READ_ONLY_REVIEW, (),
                                             public_math_research=enabled))

    def test_default_does_not_advertise_or_perform_public_requests(self):
        runtime = self.runtime(enabled=False)
        self.assertNotIn(SEARCH_TOOL, {tool['name'] for tool in runtime.dynamic_tools()})
        with patch('loommode.tools.public_research._get') as get:
            result = runtime.handle_call({'tool': SEARCH_TOOL, 'arguments': {'query': 'public primes'}})
        self.assertFalse(result['success'])
        get.assert_not_called()

    def test_metadata_and_full_text_keep_distinct_evidence_levels(self):
        runtime = self.runtime(enabled=True)
        version = '1802.00085v3'
        html = f'<header>{version}</header><article>A theorem <math alttext="q≥3">ignored</math> and proof.</article>'
        metadata = json.dumps({'message': {'items': [{'DOI': '10.1000/example'}]}}).encode()
        with patch('loommode.tools.public_research._get', side_effect=[metadata, html.encode()]) as get:
            found = runtime.handle_call({'tool': SEARCH_TOOL, 'arguments': {'query': 'arithmetic progressions & primes'}})
            article = runtime.handle_call({'tool': READ_TOOL, 'arguments': {'version': version}})
        self.assertEqual(found['output']['level'], 'BIBLIOGRAPHY')
        self.assertIn('%26', get.call_args_list[0].args[0])
        self.assertEqual(article['output']['text'], 'A theorem q≥3 and proof.')
        self.assertEqual(article['output']['level'], 'ARTICLE_TEXT')
        self.assertEqual(article['output']['version'], version)
        bibliography_receipt, article_receipt = (item.as_dict()['research_evidence'] for item in runtime.audit)
        self.assertEqual(bibliography_receipt['items_returned'], 1)
        self.assertEqual(bibliography_receipt['source'], 'https://api.crossref.org/works')
        self.assertEqual(article_receipt['version'], version)
        self.assertEqual(article_receipt['excerpt_sha256'], sha256(article['output']['text'].encode()).hexdigest())
        self.assertNotIn('text', article_receipt)

    def test_foreign_url_and_unversioned_source_are_rejected_before_network(self):
        runtime = self.runtime(enabled=True)
        with patch('loommode.tools.public_research._get') as get:
            for value in ('https://example.invalid/a', '1802.00085'):
                result = runtime.handle_call({'tool': READ_TOOL, 'arguments': {'version': value}})
                self.assertFalse(result['success'])
        get.assert_not_called()

    def test_html_pages_reuse_only_a_verified_version_and_preserve_offset_evidence(self):
        runtime = self.runtime(enabled=True)
        version = '1802.00085v3'
        content = 'a' * 10_000 + 'b' * 10_000 + 'end'
        raw = f'<header>{version}</header><article>{content}</article>'.encode()

        def read(**arguments):
            return runtime.handle_call({'tool': READ_TOOL, 'arguments': {'version': version, **arguments}})

        with patch('loommode.tools.public_research._get', side_effect=[b'<article>wrong version</article>', raw]) as get:
            self.assertEqual(read()['output']['status'], 'UNAVAILABLE')
            self.assertFalse(read(length=20_001)['success'])
            self.assertFalse(read(length=20_000, format='latex')['success'])
            first = read(length=20_000)['output']
            last = read(offset=first['next_offset'])['output']
            self.assertEqual(get.call_count, 2)
        self.assertEqual(first['text'] + last['text'], content)
        self.assertEqual(last['offset'], 20_000)
        self.assertIsNone(last['next_offset'])
        self.assertEqual(first['text_length'], len(content))
        self.assertEqual(first['sha256'], sha256(raw).hexdigest())
        self.assertEqual(last['sha256'], first['sha256'])
        self.assertEqual(runtime.audit[-1].as_dict()['research_evidence']['text_length'], len(content))

    def test_arxiv_catalog_supplies_version_without_claiming_full_text(self):
        runtime = self.runtime(enabled=True)
        raw = b'''<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><id>http://arxiv.org/abs/1802.00085v3</id><title>  A theorem  </title></entry>
          <entry><id>https://example.invalid/abs/1802.00085v3</id><title>Foreign</title></entry>
          <entry><id>https://arxiv.org/abs/1802.00085</id><title>Unpinned</title></entry>
        </feed>'''
        args = {'query': 'prime number theorem', 'catalog': 'arxiv'}
        with patch('loommode.tools.public_research._get_arxiv_catalog', side_effect=[raw, b'<!DOCTYPE feed><feed/>']) as get:
            valid = runtime.handle_call({'tool': SEARCH_TOOL, 'arguments': args})['output']
            malformed = runtime.handle_call({'tool': SEARCH_TOOL, 'arguments': args})['output']
        self.assertEqual(valid['items'], [{'version': '1802.00085v3', 'title': 'A theorem',
                                          'source': 'https://arxiv.org/abs/1802.00085v3', 'doi': None}])
        self.assertEqual(valid['level'], 'BIBLIOGRAPHY')
        self.assertEqual(valid['sha256'], sha256(raw).hexdigest())
        self.assertEqual(malformed['status'], 'UNAVAILABLE')
        self.assertEqual(runtime.audit[-1].as_dict()['research_evidence']['status'], 'UNAVAILABLE')
        self.assertTrue(get.call_args.args[0].startswith('https://export.arxiv.org/api/query?'))

    def test_arxiv_latex_is_read_without_extracting_archive_members(self):
        _versioned_article_html.cache_clear()
        self.addCleanup(_versioned_article_html.cache_clear)
        runtime = self.runtime(enabled=True)
        document = rb'\documentclass{article}\begin{document}A theorem.\end{document}'
        output = BytesIO()
        with tarfile.open(fileobj=output, mode='w') as tar:
            for name in ('paper/main.tex', '../escape.tex'):
                member = tarfile.TarInfo(name)
                member.size = len(document)
                tar.addfile(member, BytesIO(document))
            target = tarfile.TarInfo('outside.tex')
            target.type = tarfile.SYMTYPE
            target.linkname = '../outside.tex'
            tar.addfile(target)
        raw = gzip.compress(output.getvalue())
        args = {'version': '1802.00085v3', 'format': 'latex'}
        html_without_article = b'<html><p>1802.00085v3</p></html>'
        with patch('loommode.tools.public_research._get', side_effect=[html_without_article, raw, raw]) as get:
            refused = runtime.handle_call({'tool': READ_TOOL, 'arguments': {**args, 'file': '../escape.tex'}})
            self.assertFalse(refused['success'])
            get.assert_not_called()
            unavailable = runtime.handle_call({'tool': READ_TOOL, 'arguments': {'version': args['version']}})
            self.assertTrue(unavailable['success'])
            self.assertEqual(unavailable['output']['status'], 'UNAVAILABLE')
            self.assertNotIn('text', unavailable['output'])
            index = runtime.handle_call({'tool': READ_TOOL, 'arguments': args})['output']
            text = runtime.handle_call({'tool': READ_TOOL, 'arguments': {**args, 'file': index['files'][0]}})['output']
        self.assertEqual(index['files'], ['paper/main.tex'])
        self.assertEqual(index['level'], 'ARTICLE_LATEX_INDEX')
        self.assertEqual(text['level'], 'ARTICLE_LATEX')
        self.assertEqual(text['sha256'], sha256(raw).hexdigest())
        self.assertEqual(text['file_sha256'], sha256(document).hexdigest())
        self.assertEqual(text['text'], document.decode())
        self.assertFalse((self.workspace / 'paper').exists())

    def test_task_cannot_grant_public_research_above_stage(self):
        stage = ToolPolicy(self.workspace, ToolProfile.BOUNDED_DEVELOPMENT, ('calc.py',), ('calc.py',))
        task = ToolPolicy(self.workspace, ToolProfile.BOUNDED_DEVELOPMENT, ('calc.py',), ('calc.py',),
                          public_math_research=True)
        with self.assertRaisesRegex(LoomModeError, 'exceeds Stage grant'):
            task.preflight(bound=stage)

    def test_pinned_lean_source_preserves_lines_commits_and_digest(self):
        runtime = self.runtime(enabled=True)
        example = {'repository': 'mathlib4', 'commit': 'a' * 40,
                   'path': 'Mathlib/Some/Lemma.lean'}
        content = 'import Mathlib\n\n-- λ\n' + 'x' * 10_000
        raw = content.encode()
        self.assertIn(LEAN_SOURCE_TOOL, {tool['name'] for tool in runtime.dynamic_tools()})
        with patch('loommode.tools.public_research._get', return_value=raw) as get:
            first = runtime.handle_call({'tool': LEAN_SOURCE_TOOL, 'arguments': example})['output']
            second = runtime.handle_call({
                'tool': LEAN_SOURCE_TOOL, 'arguments': {**example, 'offset': first['next_offset']}})['output']
        base = 'https://raw.githubusercontent.com/leanprover-community/mathlib4'
        get.assert_called_with(f'{base}/{example["commit"]}/{example["path"]}',
                               accept='text/plain', limit=1_000_000)
        self.assertEqual(first['text'] + second['text'], content)
        self.assertEqual(first['sha256'], second['sha256'])
        self.assertEqual(first['sha256'], sha256(raw).hexdigest())
        self.assertIsNone(second['next_offset'])

    def test_lean_source_blocks_other_repos_moving_refs_and_paths_before_fetch(self):
        runtime = self.runtime(enabled=True)
        base = {'repository': 'lean4', 'commit': '1' * 40, 'path': 'README.md'}
        with patch('loommode.tools.public_research._get') as get:
            for field, value in (('repository', 'private/other'), ('commit', 'master'),
                                 ('path', '../secret.lean'), ('path', 'foo/%2e%2e/bar.lean'),
                                 ('path', 'foo\\bar.lean'), ('offset', True)):
                with self.subTest(field=field, value=value):
                    result = runtime.handle_call({'tool': LEAN_SOURCE_TOOL, 'arguments': {**base, field: value}})
                    self.assertFalse(result['success'])
            result = self.runtime(enabled=False).handle_call({'tool': LEAN_SOURCE_TOOL, 'arguments': base})
            self.assertFalse(result['success'])
            get.assert_not_called()

    def test_lean_release_is_resolved_before_any_source_read(self):
        runtime = self.runtime(enabled=True)
        commit = '2' * 40
        evidence = json.dumps({'sha': commit}).encode()
        arguments = {'repository': 'lean4', 'release': 'v4.19.0', 'path': 'README.md'}
        with patch('loommode.tools.public_research._get', side_effect=[evidence, b'# Lean']) as get:
            body = runtime.handle_call({'tool': LEAN_SOURCE_TOOL, 'arguments': arguments})['output']
        self.assertEqual(body['commit'], commit)
        self.assertEqual(body['release_receipt_sha256'], sha256(evidence).hexdigest())
        self.assertEqual(body['source'], f'https://raw.githubusercontent.com/leanprover/lean4/{commit}/README.md')
        self.assertEqual(body['release_lookup'], 'https://api.github.com/repos/leanprover/lean4/commits/v4.19.0')
        self.assertEqual([call.args[0] for call in get.call_args_list], [body['release_lookup'], body['source']])
        with patch('loommode.tools.public_research._get', return_value=b'{"sha":"main"}') as get:
            refused = runtime.handle_call({'tool': LEAN_SOURCE_TOOL, 'arguments': {'commit': commit, **arguments}})
            self.assertFalse(refused['success'])
            get.assert_not_called()
            malformed = runtime.handle_call({'tool': LEAN_SOURCE_TOOL, 'arguments': arguments})['output']
            self.assertEqual(malformed['status'], 'UNAVAILABLE')
            self.assertEqual(get.call_count, 1)
