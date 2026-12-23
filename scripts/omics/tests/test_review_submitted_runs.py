import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('review_runs', Path(__file__).parents[1] / 'review-submitted-runs.py')
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


class SubmittedRunReviewTests(unittest.TestCase):
    def fixture(self):
        entry = {
            'protocol_id': 'mfass-v2', 'protocol_version': 'revision', 'dataset_id': 'mfass-assay-pairs-v2',
            'scope': 'full', 'completion': 'complete', 'coverage': {'denominator': 8324, 'scored': 8324, 'unscored': 0},
            'predictions_sha256': 'a' * 64, 'prepared_sha256': 'b' * 64, 'model_name': 'Training prior',
            'metrics': {'auroc': 0.5, 'average_precision_sklearn': 315 / 8324}, 'metric_path': ['metrics'],
            'data_verification': 'pinned_source_bytes', 'audit_run': None,
        }
        report = {k: copy.deepcopy(v) for k, v in entry.items() if k not in ['model_name', 'metric_path', 'audit_run']}
        report['model'] = {'name': entry['model_name']}
        report['independently_reproduced'] = False
        return entry, {'report': report, 'bundle': copy.deepcopy(report), 'audit': {'checks': {'metrics': True}}}

    def test_valid_bound_artifacts(self):
        entry, docs = self.fixture()
        review.validate_artifacts(entry, docs)

    def test_rejects_changed_metrics_and_run_identities(self):
        for key, value in [('predictions_sha256', 'c' * 64), ('dataset_id', 'another'),
                           ('metrics', {'auroc': 0.7})]:
            with self.subTest(key=key):
                entry, docs = self.fixture()
                docs['bundle'][key] = value
                with self.assertRaises(ValueError):
                    review.validate_artifacts(entry, docs)

    def test_rejects_empty_or_failed_audit(self):
        for checks in [{}, [], {'metrics': False}, [{'status': 'failed'}]]:
            entry, docs = self.fixture()
            docs['audit']['checks'] = checks
            with self.assertRaises(ValueError):
                review.validate_artifacts(entry, docs)

    def test_rejects_paper_reproduction_and_full_proteingym_claims(self):
        entry, docs = self.fixture()
        docs['bundle']['independently_reproduced'] = True
        with self.assertRaises(ValueError):
            review.validate_artifacts(entry, docs)
        entry, docs = self.fixture()
        for obj in [entry, docs['report'], docs['bundle']]:
            obj['protocol_id'] = 'proteingym-v1.3-dms-substitutions'
        with self.assertRaisesRegex(ValueError, 'not a full track'):
            review.validate_artifacts(entry, docs)

    def test_rejects_unpinned_or_external_source_before_fetch(self):
        for url in ['https://example.org/private.json',
                    'https://raw.githubusercontent.com/rewire-bio/rewire-benchmarks/main/research/report.json',
                    'https://raw.githubusercontent.com/rewire-bio/rewire-benchmarks/' + 'a' * 40 + '/research/../private.json']:
            with self.assertRaisesRegex(ValueError, 'Unpinned'):
                review.load_artifacts({'artifacts': {'report': {'url': url}}})

    def test_reaudit_binds_prediction_and_metrics(self):
        entry, docs = self.fixture()
        docs['audit'] = {'metrics': entry['metrics'], 'prediction_digest_verification': 'passed',
                         'prepared_and_code_binding': 'passed', 'predictions_sha256': entry['predictions_sha256'],
                         'prepared_sha256': entry['prepared_sha256'], 'code_hash_start': 'code', 'code_hash_end': 'code'}
        review.validate_artifacts(entry, docs)
        docs['audit']['predictions_sha256'] = 'other'
        with self.assertRaisesRegex(ValueError, 'identity'):
            review.validate_artifacts(entry, docs)

    def test_a_single_proteingym_assay_is_checked_against_its_audit_run(self):
        entry, docs = self.fixture()
        metrics = {'spearman': 0.41, 'ndcg': 0.72}
        entry |= {'protocol_id': 'proteingym-v1.3-dms-substitutions', 'scope': 'subset', 'completion': 'partial',
                  'metrics': metrics, 'metric_path': ['assay'], 'audit_run': 'run-2'}
        for doc in (docs['report'], docs['bundle']):
            doc |= {'protocol_id': entry['protocol_id'], 'scope': 'subset', 'completion': 'partial'}
        docs['report']['assay'] = metrics
        docs['bundle']['metrics'] = {'per_assay': {'AMFR_HUMAN_Tsuboyama_2023_4G3O': {'metrics': metrics}}}
        run = {'run': 'run-2', 'independent_metric_recomputation': 'passed', **metrics,
               'prediction_digest_verification': 'passed', 'prepared_and_code_binding': 'passed',
               'predictions_sha256': entry['predictions_sha256']}
        docs['audit'] = {'runs': [{'run': 'run-1'}, run], 'prepared_sha256': entry['prepared_sha256'],
                         'code_hash_start': 'code', 'code_hash_end': 'code'}
        review.validate_artifacts(entry, docs)
        for change, message in (({'ndcg': 0.7}, 'Audit metrics mismatch'), ({'independent_metric_recomputation': 'skipped'}, 'Metrics not checked'),
                                ({'run': 'run-1'}, 'ambiguous')):
            broken = copy.deepcopy(docs)
            broken['audit']['runs'][1] |= change
            with self.assertRaisesRegex(ValueError, message):
                review.validate_artifacts(entry, broken)


class FetchQueueAndCommandTests(unittest.TestCase):
    """Reading the pinned files, by git or by HTTP, the private queue check and the command."""

    BASE = 'https://raw.githubusercontent.com/rewire-bio/rewire-benchmarks/' + 'a' * 40 + '/research/'

    def entries(self):
        import hashlib
        import json
        entries, files = [], {}
        for n in range(10):
            entry, docs = SubmittedRunReviewTests().fixture()
            entry['evaluation_id'] = f'eval-{n}'
            entry['artifacts'] = {}
            for role, document in docs.items():
                raw = json.dumps({**document, 'n': n}).encode()
                url = f'{self.BASE}run{n}/{role}.json'
                files[url] = raw
                entry['artifacts'][role] = {'url': url, 'sha256': hashlib.sha256(raw).hexdigest()}
            entries.append(entry)
        return entries, files

    def patched(self, files):
        from unittest import mock

        class Response:
            def __init__(self, url, final=None):
                self.url, self.raw = final or url, files[url]

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, limit):
                return self.raw[:limit]

        def from_git(command):
            commit, path = command[-1].split(':', 1)
            return files[f'https://raw.githubusercontent.com/rewire-bio/rewire-benchmarks/{commit}/{path}']

        return (mock.patch.object(review, 'urlopen', lambda url, timeout: Response(url)),
                mock.patch.object(review.subprocess, 'check_output', from_git), Response)

    def test_files_are_read_by_http_or_from_a_local_clone_and_checked(self):
        from unittest import mock
        entries, files = self.entries()
        by_http, by_git, Response = self.patched(files)
        with by_http, by_git:
            self.assertEqual(review.load_artifacts(entries[0]), review.load_artifacts(entries[0], Path('/runner')))
            changed = copy.deepcopy(entries[1])
            changed['artifacts']['report']['sha256'] = '0' * 64
            with self.assertRaisesRegex(ValueError, 'checksum'):
                review.load_artifacts(changed)
            files[entries[2]['artifacts']['report']['url']] = b' ' * 2_000_002
            with self.assertRaisesRegex(ValueError, 'size'):
                review.load_artifacts(entries[2])
        with mock.patch.object(review, 'urlopen', lambda url, timeout: Response(url, 'https://elsewhere.example/x')):
            with self.assertRaisesRegex(ValueError, 'redirect'):
                review.load_artifacts(entries[3])

    def test_the_command_counts_verified_sets_and_private_acknowledgements(self):
        import contextlib
        import io
        import json
        import sys
        import tempfile
        from unittest import mock
        entries, files = self.entries()
        by_http, by_git, _ = self.patched(files)
        with tempfile.TemporaryDirectory() as folder:
            manifest = Path(folder) / 'manifest.json'
            manifest.write_text(json.dumps({'evaluations': entries}))
            queue = Path(folder) / 'queue'
            queue.mkdir()
            for n, entry in enumerate(entries):
                source = entry['artifacts']['report']['url'].replace('raw.githubusercontent.com/rewire-bio/rewire-benchmarks/',
                                                                     'github.com/rewire-bio/rewire-benchmarks/blob/')
                (queue / f'{n}.json').write_text(json.dumps({
                    'arguments': {'source_url': source}, 'bundle': json.loads(files[entry['artifacts']['bundle']['url']]),
                    'status': 'submitted', 'tracking': {'status': 'submitted', 'id': f'sub-{n}'},
                    'receipt': {'submission': {'id': f'sub-{n}'}}}))

            def run(*argv):
                out = io.StringIO()
                with by_http, by_git, mock.patch.object(review, 'MANIFEST', manifest), \
                        mock.patch.object(sys, 'argv', ['review-submitted-runs.py', *argv]), contextlib.redirect_stdout(out):
                    review.main()
                return json.loads(out.getvalue())

            self.assertEqual(run(), {'public_artifact_sets_verified': 10, 'private_acknowledgements_verified': None,
                                     'new_executions': 0, 'publication_writes': 0})
            self.assertEqual(run('--private-queue', str(queue), '--runner-repo', folder)['private_acknowledgements_verified'], 10)
            last = json.loads((queue / '9.json').read_text())
            last['tracking']['id'] = last['receipt']['submission']['id'] = 'sub-0'
            (queue / '9.json').write_text(json.dumps(last))
            with self.assertRaisesRegex(ValueError, 'Duplicate private submission identity'):
                run('--private-queue', str(queue))
            self.assertNotIn('sub-', json.dumps(run()))


if __name__ == '__main__':
    unittest.main()
