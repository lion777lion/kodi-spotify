"""Lion Stream window for Kodi 22. Import this module from the add-on."""
import xbmc
import xbmcgui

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
        self.props = {}
        self.render(self.bridge.snapshot())
        if self.unsubscribe is None:
            self.unsubscribe = self.bridge.subscribe(self.render)
        self.setFocusId(602)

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
        if rows is self.rows or rows == self.rows:
            return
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
        if append:
            self.addItems(items)
            self.rows = rows
            return
        self.clearList()
        self.rows = rows
        if items:
            self.addItems(items)
            self.setCurrentListPosition(index)
        else:
            self.setFocusId(602)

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
            try:
                self.bridge.dispatch("stop")
                self.stop_sent = True
            finally:
                self.close()


def open_player(bridge, addon_path):
    """Call from an add-on UI script, never block the Soloist event loop."""
    if xbmc.getSkinDir() != "skin.lion.material":
        raise RuntimeError("Lion Material with LionStream.xml is required")
    window = LionStreamWindow(XML, addon_path)
    window.bridge = bridge
    window.unsubscribe = None
    window.stop_sent = False
    window.leaving = False
    window.rows = None
    try:
        window.doModal()
    finally:
        window.leaving = True
        try:
            if not window.stop_sent:
                bridge.dispatch("stop")
        finally:
            if window.unsubscribe is not None:
                window.unsubscribe()

