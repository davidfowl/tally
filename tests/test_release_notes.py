"""The release workflow must publish the draft's notes as they were written.

Runs the real script from release.yml, with a stand-in for the gh command.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='the workflow runs on Linux')

WORKFLOW = Path(__file__).parent.parent / '.github/workflows/release.yml'
NOTES = '''## What's Changed

Intro.

- one
- two

After the list.

---

After a rule.

```yaml
a: 1

b: 2
```'''
FOOTER = '\n\n---\n\n**Commit:** abc\n**E2E Status:** Pending...\n'


def publish(tmp_path, draft, **env):
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))['jobs']
    script, = [step['run'] for job in jobs.values() for step in job['steps']
               if step.get('name') == 'Build release body']
    (tmp_path / 'draft').write_bytes(draft.encode())
    gh = tmp_path / 'gh'
    gh.write_text(f'#!/bin/sh\ncat "{tmp_path}/draft"\n')
    gh.chmod(0o755)
    settings = {'USE_EXISTING': 'true', 'RELEASE_NOTES': '', 'TAG': 'v1', **env}
    subprocess.run(['bash', '-eo', 'pipefail', '-c', script], cwd=tmp_path, check=True, capture_output=True,
                   env={**os.environ, **settings, 'PATH': f"{tmp_path}:{os.environ['PATH']}"})
    notes, found, _ = (tmp_path / 'body.md').read_text().partition('\n---\n\n### Update\n')
    return notes if found else None


@pytest.mark.parametrize('draft', [
    NOTES + FOOTER,
    '\n\n' + NOTES + '\n\n',                    # footer deleted by hand
    (NOTES + FOOTER).replace('\n', '\r\n'),     # saved in GitHub's editor
], ids=['generated', 'edited', 'windows-newlines'])
def test_notes_are_published_unchanged(tmp_path, draft):
    assert publish(tmp_path, draft) == NOTES + '\n'


def test_notes_given_to_the_workflow_replace_the_draft(tmp_path):
    notes = publish(tmp_path, NOTES + FOOTER, USE_EXISTING='false', RELEASE_NOTES='New.\n\n- x')
    assert notes == "## What's Changed\n\nNew.\n\n- x\n"


def test_empty_draft_publishes_only_the_install_steps(tmp_path):
    assert publish(tmp_path, FOOTER) is None
    assert (tmp_path / 'body.md').read_text().startswith('### Update')
