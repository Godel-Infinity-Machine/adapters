"""Read the published Flash descriptor as data. Do not run the installer."""
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import urlopen

SOURCES = [
    "https://cdn.deepseek.com/api-docs/codex-deepseek-setup-en.sh",
    "https://api-docs.deepseek.com/quick_start/agent_integrations/codex/",
]

class Code(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inside = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == 'pre':
            self.inside = True

    def handle_endtag(self,tag):
        if tag == 'pre':
            self.inside = False
            self.parts.append('\n')

    def handle_data(self,data):
        if self.inside:
            self.parts.append(data)


def profile(text):
    for pos in re.finditer(r'\{\s*"slug"\s*:\s*"deepseek-flash"',text):
        try:
            item, _ = json.JSONDecoder().raw_decode(text[pos.start():])
        except ValueError:
            continue
        if (item.get('tool_mode') == 'code_mode_only' and
            item.get('context_window') == 1048576 and
            item.get('default_reasoning_level') == 'high' and
            item.get('model_messages', {}).get('instructions_template') and
            item.get('base_instructions')):
            return {'models':[item]}
    raise ValueError('Official Flash Code Mode metadata not found')


def download():
    for url in SOURCES:
        try:
            with urlopen(url,timeout=15) as r:
                if not r.url.startswith(('https://api-docs.deepseek.com/','https://cdn.deepseek.com/')):
                    raise ValueError('Unexpected profile source')
                text = r.read(3_000_000).decode()
            if not url.endswith('.sh'):
                parser = Code()
                parser.feed(text)
                text = ''.join(parser.parts)
            Path('flash.json').write_text(json.dumps(profile(text),ensure_ascii=False))
            print('DeepSeek Flash descriptor validated from',url)
            return
        except Exception as exc:
            print('Profile extraction',type(exc).__name__)
    raise RuntimeError('No validated catalog. Stopping before live step.')


if __name__ == '__main__':
    download()
