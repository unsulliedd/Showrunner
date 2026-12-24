import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// A finished subtitle's lines as a table, with their keys and row menu, the same wherever they show (the Review
// screen, the Lines panel). Each view picks its columns (`shown`) from start, end, duration, reference, finished and
// quality. The times, the duration and the quality have widths of their own; the reference and the finished text
// share what is left, equally until the user moves the divider between them. The dividers beside the headings size
// the columns and are kept in the settings. Keys: ↑ ↓ a line, Enter edit (Enter keeps, Escape drops), Alt+← → the end
// and Alt+Shift+← → the start by 0.1 s, F8 and Shift+F8 the next or previous line that needs a look, Delete the line,
// Ctrl+Z and Ctrl+Y. `actions` (the view's Python object) carries every action out; this only draws and passes keys
// on.
FocusScope {
    id: lines

    property var rows: []
    property var actions
    property var shown: ["start", "end", "duration", "reference", "finished", "quality"]
    property int current: 0
    property int editingIndex: -1

    // The widths the user gave, by column, from the settings; the reference's as thousandths of the room it shares.
    property var chosen: app.line_columns()
    readonly property int room: list.width - Theme.space_lg  // less the scroll bar
    readonly property var fixed: ({
        "start": clamp(chosen.start ?? Theme.line_time_width, Theme.line_time_width),
        "end": clamp(chosen.end ?? Theme.line_time_width, Theme.line_time_width),
        "duration": clamp(chosen.duration ?? Theme.column_min_width, Theme.column_min_width),
        "quality": clamp(chosen.quality ?? Theme.line_marks_width, Theme.line_marks_width)
    })
    readonly property int shared: Math.max(Theme.column_min_width, room - ["start", "end", "duration", "quality"]
        .filter(key => shown.includes(key)).reduce((sum, key) => sum + fixed[key], 0))
    // Never far from even, so no saved value can leave one of the two a sliver.
    readonly property real referencePart: Math.max(0.25, Math.min(0.75, (chosen.reference ?? 500) / 1000))
    readonly property int referenceWidth: !shown.includes("reference") ? 0
        : shown.includes("finished") ? Math.round(shared * referencePart) : shared
    readonly property var columns: ({
        "start": shown.includes("start") ? fixed.start : 0,
        "end": shown.includes("end") ? fixed.end : 0,
        "duration": shown.includes("duration") ? fixed.duration : 0,
        "reference": referenceWidth,
        "finished": shown.includes("finished") ? shared - referenceWidth : 0,
        "quality": shown.includes("quality") ? fixed.quality : 0
    })
    readonly property var order: ["start", "end", "duration", "reference", "finished", "quality"].filter(
        key => shown.includes(key))

    // A fixed column keeps at least the least width a column with a divider keeps, and at most twice its own.
    function clamp(width, own) {
        return Math.max(Theme.column_min_width, Math.min(width, 2 * own))
    }

    function choose(column, value) {
        const next = Object.assign({}, chosen)
        next[column] = value
        chosen = next
    }

    function save() {
        app.save_line_columns(chosen)
    }

    // Where a column's right edge lies.
    function edge(key) {
        let x = 0
        for (const k of order) {
            x += columns[k]
            if (k === key)
                return x
        }
        return x
    }

    // A divider at the right of `key` moved to `x`: a fixed column takes the width, the reference its part of the
    // shared room, and the finished text's divider gives the quality what lies right of it.
    function moved(key, x) {
        const left = edge(key) - columns[key]
        if (key === "reference")
            choose("reference", Math.round(1000 * Math.max(0.25, Math.min(0.75, (x - left) / shared))))
        else if (key === "finished")
            choose("quality", clamp(room - x, Theme.line_marks_width))
        else
            choose(key, clamp(x - left, key === "duration" ? Theme.column_min_width : Theme.line_time_width))
    }

    // The line the selected row shows, by its index in the laid subtitle; -1 for a cleanup row or none.
    function lineIndex() {
        const r = rows[current]
        return r && r.kind === "line" ? r.index : -1
    }

    function show(index) {
        const at = rows.findIndex(r => r.kind === "line" && r.index === index)
        if (at >= 0) {
            current = at
            list.positionViewAtIndex(at, ListView.Contain)
        }
    }

    // The same near the top of the table, with the line before it, so what follows the line shows too.
    function open(index) {
        show(index)
        list.positionViewAtIndex(Math.max(0, current - 1), ListView.Beginning)
    }

    // The header: the columns' names, a line under them, and the dividers that size them, the table's only upright
    // lines.
    Item {
        id: header

        width: lines.room
        height: Theme.row_md

        Row {
            anchors.fill: parent

            Repeater {
                model: lines.order

                delegate: Item {
                    required property string modelData

                    width: lines.columns[modelData]
                    height: header.height

                    UiText {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.leftMargin: Theme.cell_pad_x
                        anchors.rightMargin: Theme.cell_pad_x
                        anchors.verticalCenter: parent.verticalCenter
                        horizontalAlignment: parent.modelData === "duration" ? Text.AlignRight : Text.AlignLeft
                        text: Strings.t("review.column." + parent.modelData)
                        color: Theme.faint
                        font.pixelSize: Theme.text_xs
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                }
            }
        }

        Rectangle {
            anchors.bottom: parent.bottom
            width: parent.width
            height: Theme.stroke
            color: Theme.line_strong
        }

        Repeater {
            model: lines.order.slice(0, -1)

            delegate: WidthSplit {
                required property string modelData

                objectName: "lineDivider_" + modelData
                x: lines.edge(modelData) - width / 2
                height: header.height
                name: Strings.f("review.column.width", {"column": Strings.t("review.column." + modelData)})
                value: lines.edge(modelData)
                onAdjusted: x => lines.moved(modelData, x)
                onCommitted: lines.save()
            }
        }
    }

    ListView {
        id: list

        anchors.fill: parent
        anchors.topMargin: header.height
        clip: true
        focus: true
        // A count, not the rows: a new list of rows after each action would make every row again and send the view
        // back to the top.
        model: lines.rows.length
        currentIndex: lines.current
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: Scroller {}

        // The row being edited, so that a click or a key elsewhere in the list can still keep its text.
        property LineRow editingRow: null

        function keepEdit() {
            if (lines.editingIndex >= 0 && editingRow)
                editingRow.keepEdit()
        }

        delegate: LineRow {
            required property int index

            modelData: lines.rows[index] ?? ({})
            width: lines.room
            columns: lines.columns
            actions: lines.actions
            shown: lines.shown
            selected: index === lines.current
            editing: lines.editingIndex === modelData.index && modelData.kind === "line"
            onChosen: {
                if (lines.editingIndex !== modelData.index)
                    list.keepEdit()
                lines.current = index
                list.forceActiveFocus()
            }
            onMenuAsked: lineMenu.popup()
            onEdited: text => {
                lines.editingIndex = -1
                lines.actions.edit(modelData.index, text)
                list.forceActiveFocus()
            }
            onDropped: {
                lines.editingIndex = -1
                list.forceActiveFocus()
            }
            onEditingChanged: {
                if (editing) {
                    list.editingRow = this
                    startEditing()
                }
            }
        }

        Keys.onPressed: event => {
            const line = lines.lineIndex()
            const alt = event.modifiers & Qt.AltModifier
            const shift = event.modifiers & Qt.ShiftModifier
            const ctrl = event.modifiers & Qt.ControlModifier
            if (lines.editingIndex >= 0 && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)) {
                list.keepEdit()
            } else if (lines.editingIndex >= 0 && event.key === Qt.Key_Escape) {
                lines.editingIndex = -1
            } else if (event.key === Qt.Key_Down && !alt) {
                lines.current = Math.min(lines.current + 1, lines.rows.length - 1)
            } else if (event.key === Qt.Key_Up && !alt) {
                lines.current = Math.max(lines.current - 1, 0)
            } else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && line >= 0) {
                lines.editingIndex = line
            } else if ((event.key === Qt.Key_Left || event.key === Qt.Key_Right) && alt && line >= 0) {
                const later = event.key === Qt.Key_Right
                if (shift)
                    lines.actions.move_start(line, later)
                else
                    lines.actions.move_end(line, later)
            } else if (event.key === Qt.Key_F8) {
                const found = lines.actions.next_look(line, !shift)
                if (found >= 0)
                    lines.show(found)
            } else if (event.key === Qt.Key_Delete && line >= 0) {
                lines.actions.remove_line(line)
            } else if (ctrl && event.key === Qt.Key_Z) {
                lines.actions.undo()
            } else if (ctrl && event.key === Qt.Key_Y) {
                lines.actions.redo()
            } else {
                return
            }
            list.positionViewAtIndex(lines.current, ListView.Contain)
            event.accepted = true
        }
    }

    // Keeps the text of a line being edited, for what is about to act on the file.
    function keepEdit() {
        list.keepEdit()
    }

    // Split and the moves of words ask where to cut.
    WordGapPopup {
        id: gaps

        onPicked: (key, line, at) => {
            if (key === "split")
                lines.actions.split(line, at)
            else if (key === "words_next")
                lines.actions.words_to_next(line, at)
            else
                lines.actions.words_to_previous(line, at)
            list.forceActiveFocus()
        }
    }

    // The row menu: the line actions.
    ActionMenu {
        id: lineMenu

        objectName: "lineMenu"

        readonly property int line: lines.lineIndex()
        readonly property string text: line >= 0 ? ((lines.rows[lines.current] ?? {}).text ?? "") : ""
        readonly property bool cuttable: /\S\s+\S/.test(text)
        // Cleanup's rows lie among the lines, so the next line is looked for rather than counted.
        readonly property bool followed: lines.rows.some(row => row.kind === "line" && row.index === line + 1)
        readonly property var shown: line >= 0 ? (lines.rows[lines.current] ?? {}) : ({})

        actions: [
            {"key": "edit", "text": Strings.t("review.menu.edit"), "enabled": line >= 0},
            {"key": "delete", "text": Strings.t("review.menu.delete"), "enabled": line >= 0},
            {"key": "end_later", "text": Strings.t("review.menu.end_later"), "enabled": line >= 0, "group": true},
            {"key": "end_earlier", "text": Strings.t("review.menu.end_earlier"), "enabled": line >= 0},
            {"key": "stretch", "text": Strings.t("review.menu.stretch"), "enabled": line >= 0},
            {"key": "merge", "text": Strings.t("review.menu.merge"), "enabled": line >= 0, "group": true},
            {"key": "split", "text": Strings.t("review.menu.split"), "enabled": cuttable},
            {"key": "words_next", "text": Strings.t("review.menu.words_next"), "enabled": cuttable && followed},
            {"key": "words_previous", "text": Strings.t("review.menu.words_previous"), "enabled": cuttable && line > 0},
            {"key": "mark", "text": Strings.t((shown.marked ?? false) ? "review.unmark" : "review.mark"), "enabled": shown.translated ?? false, "group": true},
            {"key": "revert", "text": Strings.t("review.menu.revert"), "enabled": shown.edited ?? false}
        ]
        onPicked: key => {
            const line = lineMenu.line
            // A line still being typed is kept first, so the action works on what shows.
            list.keepEdit()
            lines.editingIndex = -1
            if (key === "edit")
                lines.editingIndex = line
            else if (key === "delete")
                lines.actions.remove_line(line)
            else if (key === "end_later" || key === "end_earlier")
                lines.actions.move_end(line, key === "end_later")
            else if (key === "stretch")
                lines.actions.stretch(line)
            else if (key === "merge")
                lines.actions.merge(line)
            else if (key === "split" || key === "words_next" || key === "words_previous")
                gaps.ask(key, line, (lines.rows.find(row => row.kind === "line" && row.index === line) ?? {}).text ?? "")
            else if (key === "mark")
                lines.actions.mark(line, !(lineMenu.shown.marked ?? false))
            else if (key === "revert")
                lines.actions.revert_line(line)
        }
    }
}
