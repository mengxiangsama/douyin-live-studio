"""Local-only per-anchor rules for automatic Douyin submissions."""
import json
import re
import unicodedata

EDITOR = 'div.zone-container[contenteditable="true"]'


def norm(s):
    return unicodedata.normalize('NFKC', s).strip().casefold()


def display_title(title, tags, target):
    if not target:
        return title
    return ' '.join([title, *('#'+tag for tag in tags), '@'+target[0]])


def metadata(home, path, automatic):
    config = home / 'topics.json'
    if not automatic or path.parent.name != '切片' or not config.exists():
        return [], None
    rules = json.loads(config.read_text(encoding='utf-8'))
    rule = next((v for k, v in rules.items() if norm(k) == norm(path.parent.parent.name)), None)
    if rule is None:
        return [], None
    name, handle = rule['name'], rule['handle']
    if not name.strip() or not re.fullmatch(r'[A-Za-z0-9_.-]+', handle):
        raise ValueError('请检查本机话题配置中的主播昵称与抖音号')
    words = path.stem
    sub = path.with_suffix('.ass')
    if sub.is_file() and not sub.is_symlink():
        words += '\n' + '\n'.join(re.sub(r'\{[^}]*\}', '', line.split(',', 9)[-1])
                                  for line in sub.read_text(encoding='utf-8-sig').splitlines()
                                  if line.startswith('Dialogue:'))
    tags = list(rule['tags'])
    for tag, keywords in rule.get('when', {}).items():
        if any(k and k.casefold() in words.casefold() for k in keywords):
            tags.append(tag)
    unique = {}
    for tag in tags:
        if not re.fullmatch(r'[\w]{1,30}', tag):
            raise ValueError('话题应为不含井号或空格的短词')
        unique.setdefault(norm(tag), tag)
    return list(unique.values())[:5], (name, handle)


async def mention(page, target):
    name, handle = target
    editor = page.locator(EDITOR).first
    await editor.focus()
    await page.keyboard.type(' @')
    await page.keyboard.type(handle, delay=50)
    # Require both fields on the same visible candidate, never pick the first result.
    pattern = re.compile(r'抖音号\s*[:：]?\s*' + re.escape(handle) + r'(?![\w.-])')
    by_id = page.get_by_text(pattern).filter(visible=True)
    try:
        await by_id.first.wait_for(state='visible', timeout=8000)
        nickname = re.compile(r'^\s*' + re.escape(norm(name)).replace(
            r'\(', '[（(]').replace(r'\)', '[）)]') + r'\s*$', re.I)
        if await by_id.count() != 1:
            raise ValueError('同一抖音号匹配到多个候选，未发布')
        row = by_id
        for _ in range(5):
            row = row.locator('..')
            if await row.locator(EDITOR).count():
                break
            text = await row.inner_text()
            if text.count('抖音号') != 1:
                break
            label = row.get_by_text(nickname).filter(visible=True)
            if await label.count() == 1:
                await label.click(timeout=3000)
                return
    except Exception as exc:
        raise ValueError('未能唯一核对 @ 主播，请检查候选昵称和抖音号，未发布') from exc
    raise ValueError('候选昵称与抖音号不匹配，未发布')


async def verify(page, tags, target):
    editor = page.locator(EDITOR).first
    name, handle = target
    for _ in range(12):
        text = norm(await editor.inner_text()).replace('\u200b', '')
        if all(re.search('#' + re.escape(norm(tag)) + r'(?!\w)', text) for tag in tags):
            tokens = await editor.locator(
                'a, [contenteditable="false"], [data-user-id], [data-uid], [class*="mention"]'
            ).all_inner_texts()
            if ('@' + handle not in text and any(
                    norm(t).lstrip('@').strip() == norm(name) for t in tokens)):
                return
        await page.wait_for_timeout(150)
    raise ValueError('未确认完整话题或有效 @ 用户，未发布')
