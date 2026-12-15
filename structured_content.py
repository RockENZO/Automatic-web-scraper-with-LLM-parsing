"""Preserve semantic records and table headers in bounded model inputs."""
from dataclasses import dataclass
from bs4 import BeautifulSoup, CData, Comment, NavigableString, Tag
from content import remove_explicitly_hidden

# Elements that start a new rendered line. Other elements (b, span, a, em, ...)
# are inline, so their text continues the surrounding line.
LINE_BREAK_TAGS = frozenset({
    'address', 'article', 'aside', 'blockquote', 'br', 'caption', 'dd', 'details',
    'dialog', 'div', 'dl', 'dt', 'fieldset', 'figcaption', 'figure', 'footer', 'form',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'header', 'hgroup', 'hr', 'li', 'main', 'nav',
    'ol', 'p', 'pre', 'section', 'summary', 'table', 'tbody', 'td', 'tfoot', 'th',
    'thead', 'tr', 'ul',
})
# Line-breaking elements other than <br>: an inline wrapper containing one is
# laid out on separate lines and keeps the per-element block handling.
BLOCK_TAGS = LINE_BREAK_TAGS - {'br'}


def _rendered_text(node):
    """Text with line breaks only at block-level boundaries, not inline tags."""
    parts, pending = [], [node]
    while pending:
        item = pending.pop()
        if item is None:
            parts.append('\n')
        elif type(item) in (NavigableString, CData):
            parts.append(str(item))
        elif isinstance(item, Tag):
            if item.name in LINE_BREAK_TAGS:
                parts.append('\n')
                pending.append(None)
            pending.extend(reversed(item.contents))
    return ''.join(parts)


@dataclass(frozen=True)
class Block:
    id: str
    text: str


def extract_blocks(html):
    soup = BeautifulSoup(html, 'html.parser')
    for tag in list(soup.find_all(['script', 'style', 'nav', 'noscript', 'template'])):
        tag.decompose()
    remove_explicitly_hidden(soup)
    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()
    texts = []

    def add(text):
        text = '\n'.join(line.strip() for line in text.splitlines() if line.strip())
        if text:
            texts.append(text)

    def is_record_boundary(node):
        return (node.name in ('article', 'li') or node.has_attr('data-record')
                or node.has_attr('itemscope'))

    # Inline children that wrap a block, table or record must still be
    # descended. Mark their ancestors once (stopping at an already-marked
    # one) so deep nesting stays linear instead of searching every subtree.
    contains_structure = set()
    for tag in soup.find_all(lambda tag: tag.name in BLOCK_TAGS or is_record_boundary(tag)):
        parent = tag.parent
        while parent is not None and id(parent) not in contains_structure:
            contains_structure.add(id(parent))
            parent = parent.parent

    def is_inline(child):
        if type(child) in (NavigableString, CData):
            return True
        return (isinstance(child, Tag) and child.name not in LINE_BREAK_TAGS
                and not is_record_boundary(child) and id(child) not in contains_structure)

    def children_with_inline_runs(node):
        # Consecutive text and inline tags render as one line, so they form one
        # block; emitting each string separately split values such as
        # `<span>Ada</span> <b>Lovelace</b>` across block IDs.
        items, run = [], []
        for child in node.children:
            if is_inline(child):
                run.append(child)
                continue
            if run:
                items.append(run)
                run = []
            items.append(child)
        if run:
            items.append(run)
        return items

    # Walk without a Python call frame per HTML ancestor. Real pages may
    # have deeply nested layout wrappers while containing very little text.
    pending = [soup.body or soup]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            add(''.join(_rendered_text(item) for item in node))
            continue
        if isinstance(node, NavigableString):
            add(str(node))
            continue
        if not isinstance(node, Tag):
            continue
        if node.name == 'table':
            headers = None
            for row in node.find_all('tr'):
                if row.find_parent('table') is not node:
                    continue
                cells = row.find_all(['th', 'td'], recursive=False)
                if not cells:
                    continue
                values = [
                    ' '.join(line.strip() for line in _rendered_text(cell).splitlines() if line.strip())
                    for cell in cells
                ]
                if all(cell.name == 'th' for cell in cells) and not any(
                    str(cell.get('scope', '')).lower() == 'row' for cell in cells
                ):
                    # Spanning section labels do not define replacement columns.
                    if any(str(cell.get('colspan', '1')) != '1' for cell in cells):
                        continue
                    headers = values
                    continue
                if headers and len(headers) == len(values):
                    add('\n'.join(f'{header}: {value}' for header, value in zip(headers, values)))
                else:
                    add(' | '.join(values))
            continue
        if node.name in ('p', 'address', 'pre', 'dt', 'dd', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6') or is_record_boundary(node):
            # A wrapper is not a single record when it contains explicit child
            # records. Descend so separate cards cannot share evidence IDs.
            if not node.find('table') and not node.find(is_record_boundary):
                add(_rendered_text(node))
                continue
        pending.extend(reversed(children_with_inline_runs(node)))

    return [Block(f'b{index:04d}', text) for index, text in enumerate(texts, 1)]


def chunk_blocks(blocks, max_length=3000, overlap=200):
    if max_length < 100 or not 0 <= overlap < max_length // 2:
        raise ValueError('Invalid block chunk budget or overlap')
    chunks, current, used = [], [], 0
    for block in blocks:
        if not block.text.strip():
            continue
        # Long individual records use overlapping windows; ordinary records stay whole.
        start = 0
        while start < len(block.text):
            end = min(start + max_length - 40, len(block.text))
            if end < len(block.text):
                boundary = block.text.rfind('\n', start + (end-start)//2, end)
                if boundary < 0:
                    boundary = block.text.rfind(' ', start + (end-start)//2, end)
                if boundary > start:
                    end = boundary
            part = block.text[start:end]
            # Padding can occupy an entire window in preformatted text.
            if part.strip():
                cost = len(part) + len(block.id) + 12
                if current and used + cost > max_length:
                    chunks.append(current)
                    current, used = [], 0
                current.append(Block(block.id, part))
                used += cost
                if end < len(block.text):
                    chunks.append(current)
                    current, used = [], 0
            if end == len(block.text):
                break
            start = max(start + 1, end - overlap)
    if current:
        chunks.append(current)
    return chunks
