import subprocess
result = subprocess.run(['git', 'show', 'HEAD:linkedin-search-agent/content.js'], capture_output=True, text=True, cwd=r'C:\Users\asus\jobhunt')
if result.returncode == 0:
    lines = result.stdout.split('\n')
    for i, line in enumerate(lines):
        if 'escHtml' in line:
            # Print context
            start = max(0, i-2)
            end = min(len(lines), i+10)
            for j in range(start, end):
                print(f'{j+1}: {repr(lines[j])}')
            break
else:
    print('Git show failed:', result.stderr)