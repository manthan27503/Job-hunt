# The original file had these exact bytes for the escHtml function:
# .replace(/&/g, "&")
# .replace(/</g, "<")
# .replace(/>/g, ">")
# .replace(/"/g, """)
# .replace(/'/g, "'")

# In bytes, these are:
# "&" = b"&" = bytes [0x26, 0x61, 0x6d, 0x70, 0x3b]
# "<" = b"<" = bytes [0x26, 0x6c, 0x74, 0x3b]
# ">" = b">" = bytes [0x26, 0x67, 0x74, 0x3b]
# """ = b""" = bytes [0x26, 0x71, 0x75, 0x6f, 0x74, 0x3b]
# "'" = b"'" = bytes [0x26, 0x23, 0x33, 0x39, 0x3b]

# Let me verify by checking what the original file had at the very beginning
with open('linkedin-search-agent/content.js', 'rb') as f:
    content = f.read()

# Find the escHtml function in the original (before any patches)
# The original file is at git HEAD
import subprocess
result = subprocess.run(['git', 'show', 'HEAD:linkedin-search-agent/content.js'], capture_output=True, text=True, cwd=r'C:\Users\asus\jobhunt')
if result.returncode == 0:
    lines = result.stdout.split('\n')
    for i, line in enumerate(lines[33:45], 34):
        print(f'{i}: {repr(line)}')
else:
    print('Git show failed:', result.stderr)