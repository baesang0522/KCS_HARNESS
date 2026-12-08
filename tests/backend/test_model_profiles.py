import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from main import app
from models.codex_adapter import CodexModel, OUTPUT_SCHEMA
from settings import load_settings


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / 'tests/fixtures/runtime.yml'


class ModelProfileTests(unittest.IsolatedAsyncioTestCase):
    def test_codex_profile_starts_without_calling_model(self):
        with (patch.dict(os.environ, {'KCS_ENV': 'external-codex'}),
              patch('settings.CONFIG_PATH', FIXTURE),
              patch('models.codex_adapter.asyncio.create_subprocess_exec',
                    side_effect=AssertionError('startup must not start Codex')),
              patch('socket.socket.connect', side_effect=AssertionError('no model network at startup'))):
            with TestClient(app) as client:
                self.assertEqual(client.get('/health').json(), {'status': 'ok'})
                self.assertIsInstance(app.state.runtime.model, CodexModel)
                self.assertEqual(app.state.runtime.tool_choice, 'required')
                self.assertIs(app.state.runtime.advice_model, app.state.runtime.model)
                self.assertEqual(app.state.runtime.model.model, 'test-codex-model')
                self.assertEqual(app.state.runtime.model.reasoning_effort, 'none')

    def test_existing_gemma_profile_remains_selectable(self):
        with patch.dict(os.environ, {'KCS_ENV': 'external'}), patch('settings.CONFIG_PATH', FIXTURE):
            settings = load_settings()
        self.assertEqual(settings.llm.provider, 'openai_compatible')
        self.assertEqual(settings.llm.model, 'test-model')
        self.assertIsNone(settings.llm.reasoning_effort)

    async def test_reasoning_override_is_only_passed_when_explicit(self):
        for effort in (None, 'none'):
            async def start(*args, **kwargs):
                if effort is None:
                    self.assertNotIn('-c', args)
                else:
                    self.assertEqual(args[args.index('-c') + 1], 'model_reasoning_effort="none"')
                Path(args[args.index('--output-last-message') + 1]).write_text('{"answer":"OK"}')
                return SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b'', b'')))
            with patch('models.codex_adapter.asyncio.create_subprocess_exec', side_effect=start):
                self.assertEqual(await CodexModel('test', reasoning_effort=effort)._execute('test', OUTPUT_SCHEMA),
                                 {'answer': 'OK'})

    def run_launcher(self, environment):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(ROOT / 'start-external.sh', root / 'start-external.sh')
            (root / '.venv/bin').mkdir(parents=True)
            for name, contents in {
                'uv': '#!/bin/sh\nexit 0\n',
                'codex': '#!/bin/sh\nexit 0\n',
                '.venv/bin/python': '#!/bin/sh\nprintf "SELECTED=%s\\n" "$KCS_ENV"\n',
            }.items():
                path = root / name
                path.write_text(contents)
                path.chmod(0o755)
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ['PATH'])
            env.pop('KCS_ENV', None)
            if environment is not None:
                env['KCS_ENV'] = environment
            return subprocess.run(['bash', str(root / 'start-external.sh')],
                                  env=env, text=True, capture_output=True, check=True).stdout

    def test_launcher_defaults_to_codex(self):
        self.assertIn('SELECTED=external-codex', self.run_launcher(None))

    def test_launcher_honors_explicit_gemma_environment(self):
        result = self.run_launcher('external')
        self.assertIn('SELECTED=external\n', result)
        self.assertNotIn('SELECTED=external-codex', result)


if __name__ == '__main__':
    unittest.main()
