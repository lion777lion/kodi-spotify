"""Lion Material 1.1.6 directory adapter for Kodi 22. Copy this module into the plugin."""
def layout(rows):
    """Yield (directory entry, properties). Each row is (alignment, entries)."""
    groups = []
    count = 0
    for alignment, entries in rows:
        entries = list(entries)
        if not entries:
            continue
        if alignment not in (None, 'left', 'center', 'right'):
            raise ValueError('Expected left, center, right or None')
        for start in range(0, len(entries), 8):
            part = entries[start:start+8]
            free = 8 - len(part)
            first = {'left': 0, 'center': free, 'right': free * 2}[alignment or 'center']
            groups.append([(count + j, first + j * 2, entry) for j, entry in enumerate(part)])
            count += len(part)
    for row, group in enumerate(groups):
        for index, slot, entry in group:
            data = {'Page': row // 4 + 1, 'Line': row % 4, 'Slot': slot}
            for direction, delta in [('Up', -1), ('Down', 1)]:
                other = groups[(row + delta) % len(groups)]
                target = min(other, key=lambda x: (abs(x[1] - slot), x[1]))
                data[direction] = target[0]
                data['Parent' + direction] = target[0] + 1
            yield entry, {'Lion.' + key: str(value) for key, value in data.items()}

def add_rows(handle, rows):
    """Rows contain (alignment, [(url, xbmcgui.ListItem, is_folder), ...])."""
    import xbmcplugin
    items = []
    for entry, properties in layout(rows):
        url, item, folder = entry
        for key, value in properties.items():
            item.setProperty(key, value)
        items.append((url, item, folder))
    xbmcplugin.setProperty(handle, 'Lion.ViewMode', 'tiles' if items else 'list')
    if items:
        xbmcplugin.setProperty(handle, 'Lion.Layout', 'rows')
    xbmcplugin.addSortMethod(handle, xbmcplugin.SORT_METHOD_UNSORTED, '%L', '%h')
    if items:
        xbmcplugin.addDirectoryItems(handle, items, len(items))
