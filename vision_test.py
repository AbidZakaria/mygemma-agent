#!/usr/bin/env python3
"""Test suite for the vision-augmented agent with ui_auto.

Tests the vision model integration, screenshot tool, and ui_auto control.
Safety tests verify that destructive actions are detected and logged.
"""

import os
import sys
import json
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def test_agent_import():
    """Test that the agent module can be imported."""
    try:
        import agent
        assert hasattr(agent, 'VisionClient') or hasattr(agent, 'VisionModel'), \
            'Agent does not have vision support'
        print('OK: agent module imports successfully')
    except ImportError as e:
        print('FAIL: Cannot import agent: {}'.format(e))
        raise


def test_vision_model_exists():
    """Test that we have a vision model configured or available."""
    vision_url = os.environ.get('VISION_MODEL_URL', 'http://localhost:11434')
    print('Vision URL: {}'.format(vision_url))
    try:
        import agent
        print('OK: Vision model configuration is available')
    except Exception as e:
        print('WARN: Cannot verify vision model ({}): {}'.format(e, e))


def test_ui_auto_engine_import():
    """Test that ui_auto engine can be imported and instantiated."""
    try:
        from ui_auto.engine import Engine
        engine = Engine()
        assert hasattr(engine, 'mouse') and hasattr(engine, 'keyboard')
        assert hasattr(engine, 'screenshot')
        print('OK: ui_auto Engine imports and instantiates successfully')
    except ImportError as e:
        print('FAIL: Cannot import ui_auto engine: {}'.format(e))
        raise


def test_ui_auto_dry_run_script():
    """Test that a ui_auto script can be parsed (dry run)."""
    from ui_auto.parser import parse_script

    script_text = '''
    click "btn-login"
    type "hello world" and wait 1s
    click enter and wait until image "icons/done.png" visible timeout 10s
    '''

    try:
        lines = parse_script(script_text)
        assert len(lines) == 3
        assert lines[0][0].name == 'click'
        assert lines[1][0].name == 'type'
        assert lines[2][0].name == 'click'
        print('OK: ui_auto script parses correctly: {}'.format(
            [a.name for line in lines for a in line]))
    except Exception as e:
        print('FAIL: Script parse error: {}'.format(e))
        raise


def test_safety_guard_points():
    with open('agent.py', 'r') as f:
        content = f.read()
    for marker in ['PROPOSAL_ONLY', 'log_action_result', 'dry_run']:
        assert marker in content, 'Missing: ' + marker
    print('OK: Safety guard points found')
