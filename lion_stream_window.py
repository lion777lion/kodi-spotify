"""Lion Stream window for Kodi 22. Import this module from the add-on."""
import xbmc
import xbmcgui
from lionlog import event

XML = "LionStream.xml"
ACTIONS = {601: "previous", 602: "play_pause", 603: "stop", 604: "next",
           605: "shuffle", 606: "repeat"}


def clock(ms):
    if ms is None or ms < 0:
        return "--:--"
    minutes, seconds = divmod(int(ms) // 1000, 60)
    return f"{minutes:02d}:{seconds:02d}"


class LionStreamWindow(xbmcgui.WindowXML):
    def onInit(self):
        self.rows = None
        self.check_list = True
        self.rebound = False
        self.props = {}
        self.followed = None
        self.page_size = None
        self.browsing = False
        state = self.bridge.snapshot()
        active = self.getCurrentContainerId()
        event("window.view", stage="before", container=active, target=50)
        if active != 50:
            xbmc.executebuiltin("Container.SetViewMode(50)")
        self.render(state)
        if self.unsubscribe is None:
            self.unsubscribe = self.bridge.subscribe(self.render)
        self.setFocusId(602)

    def onFocus(self, controlId):
        self.browsing = controlId == 50
        if self.browsing:
            self.followed = None
        if controlId in ACTIONS and not self.leaving and self.rows:
            self.follow(self.props.get("Current"))

    def follow(self, key):
        """Scroll container 50 without changing the focused control."""
        if not key or self.browsing or self.followed == key or not self.rows:
            return
        target = self.indices.get(key)
        count = len(self.rows)
        if target is None or self.getListSize() != count or self.getCurrentContainerId() != 50:
            return
        if self.getCurrentListPosition() != target:
            self.setCurrentListPosition(target)
        pages = xbmc.getInfoLabel("Container(50).NumPages")
        if not pages.isdigit() or int(pages) < 1:
            return
        pages = int(pages)
        if pages > 1:
            # NumPages = ceil(count / page size). Large lists usually give
            # one exact answer. For short lists read the last row's cursor.
            low, high = (count + pages - 1) // pages, (count - 1) // (pages - 1)
            if low == high:
                self.page_size = low
            elif not self.page_size or not low <= self.page_size <= high:
                self.setCurrentListPosition(count - 1)
                last = xbmc.getInfoLabel("Container(50).Position")
                self.setCurrentListPosition(target)
                if last.isdigit() and low <= int(last) + 1 <= high:
                    self.page_size = int(last) + 1
                else:
                    # A fixed list already anchors the selected row itself.
                    self.followed = key
                    return
            size = self.page_size
            row = xbmc.getInfoLabel("Container(50).Position")
            if not row.isdigit():
                return
            # A normal Kodi list scrolls only when selection leaves its page.
            # Move the required edge into view, then select the playing row.
            top = max(0, min(target - size // 2, count - size))
            offset = target - int(row)
            if top != offset:
                self.setCurrentListPosition(top if top < offset else top + size - 1)
                self.setCurrentListPosition(target)
        self.followed = key

    def render(self, state):
        """One serialized stream of coherent snapshots, including the queue."""
        if self.leaving:
            return
        current = str(state.get("current") or "")
        status = state.get("status", "idle")
        total = state.get("duration_ms")
        position = state.get("position_ms")
        if total is not None and total > 0 and position is not None:
            position = min(position, total)
        props = {
            "Title": state.get("title") or "Lion Stream",
            "Artist": state.get("artist") or "",
            "Cover": state.get("cover") or "",
            "Time": clock(position) + " / " + clock(total or None),
            "State": status,
            "Shuffle": "true" if state.get("shuffle") else "false",
            "Repeat": state.get("repeat") or "off",
            "Current": current if status != "idle" else "",
        }
        for key, value in props.items():
            if self.props.get(key) != value:
                self.setProperty("LS." + key, value)
        self.props = props
        # The bridge must replace this immutable tuple only on queue changes.
        rows = state["queue"]
        if not rows:
            return
        if self.rows is None:
            active = self.getCurrentContainerId()
            # Allow the GUI to process the command before the first service snapshot.
            if active != 50 and not state.get("revision"):
                event("window.view", stage="pending", container=active, target=50)
                return
            event("window.view", stage="before_bind", container=active, target=50)
        if rows is self.rows or rows == self.rows:
            self.follow(props["Current"])
            if not self.check_list or not state.get("revision"):
                return
            self.check_list = False
            if self.verify("update",len(rows),0) or self.rebound:
                return
            self.rebound = True
            self.rows = None
        old = self.getCurrentListPosition() if self.rows else -1
        wanted = self.rows[old][0] if self.rows and 0 <= old < len(self.rows) else current
        items = []
        index = 0
        append = bool(self.rows and rows[:len(self.rows)] == self.rows)
        start = len(self.rows) if append else 0
        for i, (key, title, duration) in enumerate(rows[start:], start):
            item = xbmcgui.ListItem(label=title, label2=clock(duration) if duration else "")
            item.setProperty("LS.Key", key)
            items.append(item)
            if key == wanted:
                index = i
        if not append:
            self.clearList()
        self.addItems(items)
        self.rows = rows
        self.indices = {row[0]: i for i, row in enumerate(rows)}
        self.check_list = True
        if not self.verify("append" if append else "bind",len(rows),len(items)):
            if self.getListSize()!=len(rows) and len(rows)<=100:
                self.clearList()
                for key,title,duration in rows:
                    item=xbmcgui.ListItem(label=title,label2=clock(duration) if duration else "")
                    item.setProperty("LS.Key",key)
                    self.addItem(item)
                self.verify("retry",len(rows),len(rows))
        if not append:
            self.setCurrentListPosition(index)
        elif old>=0 and self.getCurrentListPosition()!=old:
            self.setCurrentListPosition(old)
        self.followed = None
        self.follow(props["Current"])

    def verify(self,stage,expected,created):
        size=self.getListSize()
        active=getattr(self,'getCurrentContainerId',lambda:None)()
        count=xbmc.getInfoLabel('Container(50).NumItems')
        visible=int(count) if count.isdigit() else None
        event('window.list',stage=stage,source=expected,created=created,
              size=size,container=active,visible=visible)
        return size==expected and active==50 and visible in (None,expected)

    def onClick(self, controlId):
        if self.leaving:
            return
        if controlId in ACTIONS:
            self.bridge.dispatch(ACTIONS[controlId])
        elif controlId == 50 and self.rows:
            pos = self.getCurrentListPosition()
            if 0 <= pos < len(self.rows):
                self.bridge.dispatch("play_item", self.rows[pos][0])

    def onAction(self, action):
        if action.getId() in (10, 92, 110) and not self.leaving:
            self.leaving = True
            self.close()
        elif action.getId() == 13 and not self.leaving:
            self.bridge.dispatch("stop")


def open_player(bridge, addon_path):
    """Call from an add-on UI script, never block the Soloist event loop."""
    if xbmc.getSkinDir() != "skin.lion.material":
        raise RuntimeError("Lion Material with LionStream.xml is required")
    window = LionStreamWindow(XML, addon_path)
    window.bridge = bridge
    window.unsubscribe = None
    window.leaving = False
    window.rows = None
    try:
        window.doModal()
    finally:
        window.leaving = True
        if window.unsubscribe is not None:
            window.unsubscribe()
