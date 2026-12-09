import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from loommode.codex.errors import LoomModeError
from loommode.host.bootstrap import CheckpointRestart
from loommode.workflow.errors import WorkflowError
from loommode.workflow.state import StateStore, WorkflowState
from loommode.workflow.transitions import Node
from tests.test_no_dev_change import NoChangeScene


class RecoveryCheckpointTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = StateStore(Path(temporary.name), "FX", "FX-A1")
        self.state = WorkflowState("FX", "FX-A1")
        self.state.in_flight_activity = "STAGE_REVIEW"
        self.store.save(self.state)

    def snapshot(self):
        raw = self.store.path.read_bytes()
        return raw, hashlib.sha256(raw).hexdigest()

    def test_pinned_read_is_nonmutating(self):
        original, digest = self.snapshot()
        self.assertEqual(self.store.read_checkpoint(expected_sha256=digest).as_dict(), self.state.as_dict())
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_stale_pin_does_not_rewrite_current_state(self):
        _, old_pin = self.snapshot()
        self.state.in_flight_activity = "STAGE_PLANNING"
        self.store.save(self.state)
        current, _ = self.snapshot()
        with self.assertRaisesRegex(WorkflowError, "recovery requires actual evidence") as rejected:
            self.store.load_for_restart(expected_sha256=old_pin)
        self.assertIn("pinned recovery source", str(rejected.exception.__cause__))
        self.assertEqual(self.store.path.read_bytes(), current)

    def test_pinned_restart_preserves_inflight_evidence_and_stops(self):
        _, digest = self.snapshot()
        result = self.store.load_for_restart(expected_sha256=digest)
        self.assertEqual(result.current_node, "RECOVERY_REQUIRED")
        self.assertEqual(result.in_flight_activity, "STAGE_REVIEW")
        self.assertTrue(result.waiting_human)
        self.assertEqual(self.store.read_checkpoint().as_dict(), result.as_dict())


class ClosedTaskCheckpointTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.scene = NoChangeScene(Path(temporary), native=True)
        self.scene.advance(Node.TASK_COMPLETE)
        self.scene.engine.step()
        self.state = self.scene.engine.state
        self.registry = self.scene.root / 'DevEnv' / 'contexts.json'
        self.registry.write_text('{}', encoding='utf-8')
        facts = {'state_store': self.scene.store, 'registry_path': self.registry,
                 'roots': {'runtime_root': self.registry.parent, 'workspace': self.scene.repo},
                 'authorities': self.scene.engine.authority}
        self.restart = CheckpointRestart(facts, self.scene.artifacts, {'binding': 'fixture'}, 'fixture_config')
        self.ledger = {'ledger_head': 'closed test ledger head', 'ledger_count': 3}
        self.caller = SimpleNamespace(checkpoint_snapshot=lambda **kwargs: self.ledger)
        closed_adapter = SimpleNamespace(close_receipt={'released': True})
        closed_engine = SimpleNamespace(owned_adapters=lambda: (closed_adapter,))
        self.supervisor = SimpleNamespace(run_id='Mfixture', _phase='CLOSED',
                                          host=SimpleNamespace(engine=closed_engine))
        self.pin = self.scene.store.path.read_bytes()
        saved = self.restart._snapshot(self.state, hashlib.sha256(self.pin).hexdigest())
        self.receipt = self.restart.publish_closed(
            self.supervisor, self.caller, {'state_sha256': saved['state_sha256'],
                                          'checkpoint': saved['checkpoint'], 'caller': self.ledger})
        self.source = (self.receipt['run_id'], self.receipt['sha256'])

    def test_original_checkpoint_validates_once_without_state_or_git_replay(self):
        state, receipt = self.restart.validate(self.source)
        self.assertEqual(state.current_node, 'TASK_SELECTION')
        self.assertEqual(receipt['checkpoint']['checkpoint_ref'], self.state.task_checkpoint_refs[self.state.task_id])
        self.restart.consume(self.source, 'Mfirst')
        with self.assertRaisesRegex(WorkflowError, 'already claimed'):
            self.restart.consume(self.source, 'Mduplicate')
        self.assertEqual(self.scene.store.path.read_bytes(), self.pin)
        self.assertEqual(self.scene.git_facts(), self.scene.before)

    def test_registry_drift_blocks_restart_without_mutating_old_state(self):
        self.registry.write_text('{"changed": true}', encoding='utf-8')
        with self.assertRaisesRegex(WorkflowError, 'Registry changed'):
            self.restart.validate(self.source)
        self.assertEqual(self.scene.store.path.read_bytes(), self.pin)

    def test_dirty_workspace_blocks_restart(self):
        (self.scene.repo / 'calc.py').write_text('dirty\n', encoding='utf-8')
        with self.assertRaisesRegex(LoomModeError, 'clean Task-start'):
            self.restart.validate(self.source)
        self.assertEqual(self.scene.store.path.read_bytes(), self.pin)

    def test_reopened_checkpoint_reaches_next_task_selection_prompt(self):
        state, receipt = self.restart.validate(self.source)
        self.restart.consume(self.source, 'Mreopened')
        reopened = SimpleNamespace(run_id='Mreopened', host=SimpleNamespace(engine=self.scene.engine),
                                   _checkpoint_origin={'run_id': self.source[0], 'sha256': self.source[1]},
                                   _agent_test_caller=self.caller)
        self.restart.record_reopened(reopened)
        current = self.scene.store.read_checkpoint()
        self.assertEqual(current.used_task_ids, state.used_task_ids)
        self.assertEqual(current.task_checkpoint_refs, state.task_checkpoint_refs)
        materials = self.scene.engine._materials(current, Node.TASK_SELECTION)
        ref = reopened._checkpoint_origin['verification_ref']
        self.assertEqual(materials[ref], self.scene.artifacts.read(ref))
        fact = self.scene.artifacts.read_json(ref)
        self.assertEqual((fact['old_run_id'], fact['new_run_id']), (self.source[0], 'Mreopened'))
        self.assertEqual(fact['checkpoint'], receipt['checkpoint'])
        self.assertFalse(fact['permissions_expanded'])
        self.assertEqual(self.scene.projection().capture().view['issues'], [])
