import subprocess
import json
import sys
from pathlib import Path

def get_file_at_commit(commit, filepath):
    """Get file content at specific commit."""
    try:
        result = subprocess.run(
            ['git', 'show', f'{commit}:{filepath}'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='ignore'
        )
        if result.returncode == 0:
            return result.stdout
        return None
    except Exception as e:
        print(f"Error getting {filepath} at {commit}: {e}")
        return None

def extract_exit_rules(content):
    """Extract exit_rules from config JSON."""
    try:
        d = json.loads(content)
        ex = d.get('exit_rules', {})
        return {
            'atr_sl_multiplier': ex.get('atr_sl_multiplier', '-'),
            'trailing_step': ex.get('trailing_step', '-'),
            'max_rr': ex.get('max_rr', '-'),
            'cooldown_bars': ex.get('cooldown_bars', '-'),
            'confirm_bars': ex.get('confirm_bars', '-'),
            'max_hold_bars': ex.get('max_hold_bars', '-'),
            'risk_pct': ex.get('risk_pct', '-'),
        }
    except:
        return None

def main():
    coins = ['ena', 'aave']
    commits = [
        ('HEAD', '当前'),
        ('d721786', 'd721786 (Apr 16 sync)'),
        ('d721786~1', 'd721786 之前'),
    ]
    
    for coin in coins:
        print(f"\n{'='*60}")
        print(f"币种: {coin.upper()}")
        print(f"{'='*60}")
        
        for commit, label in commits:
            content = get_file_at_commit(commit, f'config/strategies/{coin}02_golden.json')
            if content:
                rules = extract_exit_rules(content)
                if rules:
                    print(f"\n[{label}] ({commit}):")
                    for k, v in rules.items():
                        print(f"  {k}: {v}")
            else:
                print(f"\n[{label}]: 无法获取文件")

if __name__ == '__main__':
    main()
