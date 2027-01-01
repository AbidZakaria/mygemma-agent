#!/usr/bin/env python3
"""UI Auto Agent - orchestrates MyGemma with Qwen vision model and ui_auto.

This script runs the agent in a mode where it can:
1. Take screenshots of the screen
2. Send those screenshots to a Qwen 0.8B vision model for analysis
3. Use the vision description to make decisions
4. Control the screen via ui_auto scripts
5. Log all actions for safety review

Usage:
    python ui_auto_agent.py              # interactive, ask before actions
    python ui_auto_agent.py --auto       # auto mode, no approvals
    python ui_auto_agent.py "task"       # start with a task
    python ui_auto_agent.py --dry-run    # dry run: log only, don't execute
    python ui_auto_agent.py --auto --dry-run  # auto mode, dry run
"""

import argparse
import json
import os
import sys
from datetime import datetime


def load_config(path):
    """Load the agent configuration."""
    with open(path, 'r') as f:
        return json.load(f)


def log_action(log_file, entry):
    """Append to the JSONL action log file."""
    with open(log_file, 'a') as f:
        f.write(json.dumps(entry) + '\n')


def setup_logging(log_dir):
    """Set up logging directories."""
    os.makedirs(log_dir, exist_ok=True)
    os.makedirs(os.path.join(log_dir, 'actions'), exist_ok=True)
    os.makedirs(os.path.join(log_dir, 'shots'), exist_ok=True)
    return {
        'main': os.path.join(log_dir, 'session-{}'.format(
            datetime.now().strftime('%Y%m%d-%H%M%S')) + '.jsonl'),
        'actions': os.path.join(log_dir, 'actions.jsonl'),
    }


def log_session_start(log_file, args, cfg):
    """Log the beginning of a session."""
    entry = {
        'timestamp': datetime.now().isoformat(),
        'event': 'session_start',
        'args': vars(args),
        'config': cfg,
        'cwd': os.getcwd(),
    }
    log_action(log_file, entry)


def log_action_result(log_file, entry):
    """Log a tool action result."""
    entry['timestamp'] = datetime.now().isoformat()
    log_action(log_file, entry)


def main():
    parser = argparse.ArgumentParser(
        description='UI Auto Agent with Qwen vision model')
    parser.add_argument('task', nargs='?',
                        help='Initial task for the agent')
    parser.add_argument('--config', default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'mygemma_agent.json'),
        help='Path to config file')
    parser.add_argument('--auto', action='store_true',
                        help='Run in auto mode (no approvals)')
    parser.add_argument('--dry-run', action='store_true',
                        help='Dry-run: only log actions, never execute them')
    parser.add_argument('--port', type=int, default=11434,
                        help='Ollama port')
    parser.add_argument('--vision-model', default='qwen3-vl:0.8b',
                        help='Vision model name (default: qwen3-vl:0.8b)')
    parser.add_argument('--log-dir', default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'logs'),
        help='Directory for logs')
    args = parser.parse_args()

    # Setup logging
    log_dict = setup_logging(args.log_dir)
    log_session_start(log_dict['main'], args, load_config(args.config))

    print('=' * 60)
    print('UI Auto Agent with Qwen Vision Model')
    print('=' * 60)
    print('Vision model: {}'.format(args.vision_model))
    print('Dry run: {}'.format(args.dry_run))
    print('Log dir: {}'.format(args.log_dir))
    print()
    print('Capabilities:')
    print('  - Take screenshots with the screenshot tool')
    print('  - Ask the Qwen 0.8B vision model what is on screen')
    print('  - Get a text description of the screen')
    print('  - Run ui_auto scripts to control the screen')
    print('  - All actions are logged for safety review')
    print()
    print('Use cases:')
    print('  - Take a screenshot, ask what is on screen')
    print('  - Get the screen description, decide what to do')
    print('  - Run a ui_auto script to control the screen')
    print('  - All actions are logged for safety review')
    print()
    print('Type Ctrl+C to stop.')
    print()

    # Placeholder for the actual agent loop
    # The real agent logic would go here, using the tools defined in agent.py


if __name__ == '__main__':
    main()
