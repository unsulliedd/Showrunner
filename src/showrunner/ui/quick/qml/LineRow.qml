import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// One line of a finished subtitle, a row of the lines table wherever one shows: the columns the view shows (`shown`:
// start, end, duration, the reference's text, the finished text, edited in place, and its quality), each cell at the
// width the table gives its column (`columns`), so every row's cells start at the same place. Rows are parted by a
// thin line; the only upright lines are the header's dividers. A change a step made is kept unless declined: one
// button at the right edge declines or restores it, on the hovered or selected row and on declined rows. An edited line carries the amber dot and Revert. A translated line carries ✓, which accepts it, and ✕,
// which marks it to translate again; a marked line says so, with ↶ to unmark. The row only draws and says what was
// asked; `actions` (the view's Python object) carries it out.
Item {
    id: row

    property var modelData: ({})
    property var actions
    // The width of each column, from the table: start, end, duration, reference, finished, quality.
    property var columns: ({})
    property var shown: []
    property bool selected: false
    property bool editing: false
    readonly property bool cleanup: modelData.kind === "cleanup"
    // Shown while its lines are made again: no buttons and no editing until they are back.
    readonly property bool readOnly: modelData.readonly ?? false
    // A line whose end a timing step moved: it carries accept and decline as a cleanup change does.
    readonly property bool timingFix: modelData.fix ?? false
    readonly property bool declined: cleanup ? (modelData.declined ?? false) : (modelData.fix_declined ?? false)
    // Where the cursor stands in the text being edited, for Split and Move words.
    readonly property int cursor: editor.cursorPosition

    signal chosen()
    signal menuAsked()
    signal edited(string text)
    signal dropped()

    implicitWidth: cells.implicitWidth
    implicitHeight: Math.max(startText.implicitHeight, referenceText.implicitHeight, finished.implicitHeight,
                             quality.implicitHeight) + 2 * Theme.cell_pad_y
    height: implicitHeight

    function keepEdit() {
        row.edited(editor.text)
    }

    function startEditing() {
        editor.text = modelData.text
        editor.forceActiveFocus()
        editor.cursorPosition = editor.text.length
    }

    // A cell of column `key`: its content inset from the column's edges; none where the view leaves the column out.
    component Cell: Item {
        default property alias content: inset.data
        property string key

        width: row.columns[key] ?? 0
        height: row.height
        visible: row.shown.includes(key)

        Item {
            id: inset

            anchors.fill: parent
            anchors.leftMargin: Theme.cell_pad_x
            anchors.rightMargin: Theme.cell_pad_x
            anchors.topMargin: Theme.cell_pad_y
        }
    }

    Rectangle {
        anchors.fill: parent
        // A line of the stretch the sync's bar is on.
        color: row.selected ? Theme.select : (row.modelData.tinted ?? false) ? Theme.change_soft : "transparent"
    }

    Rectangle {
        anchors.bottom: parent.bottom
        width: parent.width
        height: Theme.stroke
        color: Theme.line
    }

    HoverHandler {
        id: hover
    }

    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onPressed: mouse => {
            row.chosen()
            if (mouse.button === Qt.RightButton && !row.cleanup && !row.readOnly)
                row.menuAsked()
        }
        onDoubleClicked: if (!row.cleanup && !row.readOnly) row.startEditing()
    }

    Row {
        id: cells

        Cell {
            key: "start"

            UiText {
                id: startText

                width: parent.width
                text: row.modelData.time ?? ""
                color: Theme.muted
                mono: true
                font.pixelSize: Theme.text_md
            }
        }

        Cell {
            key: "end"

            UiText {
                width: parent.width
                text: row.modelData.end ?? ""
                color: Theme.muted
                mono: true
                font.pixelSize: Theme.text_md
            }
        }

        Cell {
            key: "duration"

            UiText {
                width: parent.width
                horizontalAlignment: Text.AlignRight
                text: row.modelData.duration ?? ""
                color: Theme.muted
                mono: true
                font.pixelSize: Theme.text_md
            }
        }

        Cell {
            key: "reference"

            UiText {
                id: referenceText

                width: parent.width
                text: row.shown.includes("reference") ? (row.modelData.reference ?? "") : ""
                color: Theme.muted
                wrapMode: Text.WordWrap
            }
        }

        Cell {
            key: "finished"

            ColumnLayout {
                id: finished

                width: parent.width
                spacing: 0

                UiText {
                    Layout.fillWidth: true
                    visible: !row.editing
                    text: row.modelData.text ?? ""
                    color: row.cleanup && row.modelData.dropped ? Theme.drop : row.cleanup ? Theme.muted : Theme.ink
                    font.strikeout: row.cleanup && !(row.modelData.declined ?? false)
                    wrapMode: Text.WordWrap
                }

                UiText {
                    Layout.fillWidth: true
                    visible: row.cleanup && (row.modelData.after ?? "") !== ""
                    text: row.modelData.after ?? ""
                    color: Theme.change
                    wrapMode: Text.WordWrap
                }

                TextArea {
                    id: editor

                    objectName: "lineEditor"
                    Layout.fillWidth: true
                    visible: row.editing
                    // Off between edits, so it cannot keep the focus and take keys like Delete from the list.
                    enabled: row.editing
                    wrapMode: TextEdit.Wrap
                    color: Theme.ink
                    selectionColor: Theme.select
                    font.pixelSize: Theme.text_md
                    background: Rectangle {
                        color: Theme.well
                        radius: Theme.radius_sm
                        border.width: Theme.stroke
                        border.color: Theme.control
                    }
                    Keys.onPressed: event => {
                        if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && !(event.modifiers & Qt.ShiftModifier)) {
                            row.edited(text)
                            event.accepted = true
                        } else if (event.key === Qt.Key_Escape) {
                            row.dropped()
                            event.accepted = true
                        }
                    }
                }

                UiText {
                    Layout.fillWidth: true
                    visible: row.cleanup
                    text: row.modelData.why ?? ""
                    color: Theme.faint
                    font.pixelSize: Theme.text_xs
                    wrapMode: Text.WordWrap
                }
            }
        }

        // Quality: why the line needs a look, the change of its end, whether it is edited, and at the right edge the
        // change's toggle, whose room is always held so the buttons line up.
        Cell {
            key: "quality"

            Flow {
                id: quality

                // The cell is inset at the top only, so the row's middle lies half that inset higher.
                anchors.verticalCenter: parent.verticalCenter
                anchors.verticalCenterOffset: -Theme.cell_pad_y / 2
                width: parent.width - Theme.row_sm
                spacing: Theme.space_sm

                UiText {
                    visible: row.editing
                    text: Strings.t("review.editing")
                    color: Theme.faint
                    font.pixelSize: Theme.text_sm
                }

                UiText {
                    visible: !row.editing && (row.modelData.look ?? "") !== ""
                    text: row.modelData.look ?? ""
                    color: Theme.change
                    font.pixelSize: Theme.text_sm
                }

                UiText {
                    visible: (row.modelData.moved ?? "") !== ""
                    text: row.modelData.moved ?? ""
                    color: Theme.add
                    mono: true
                    font.pixelSize: Theme.text_xs
                    font.strikeout: row.modelData.fix_declined ?? false
                }

                // A translation: accept it, or mark it to translate again.
                Row {
                    objectName: "translationButtons"
                    visible: !row.editing && !row.readOnly && (row.modelData.translated ?? false)
                             && !(row.modelData.marked ?? false)
                             && !(row.modelData.accepted ?? false)
                    spacing: Theme.space_xs

                    IconButton {
                        objectName: "acceptTranslation"
                        iconName: "check"
                        label: Strings.t("review.accept_translation")
                        tip: Strings.t("review.accept_translation_tip")
                        onClicked: row.actions.accept_translation(row.modelData.index)
                    }

                    IconButton {
                        objectName: "markLine"
                        iconName: "x"
                        label: Strings.t("review.mark")
                        tip: Strings.t("review.mark_tip")
                        onClicked: row.actions.mark(row.modelData.index, true)
                    }
                }

                // Marked to translate again, and its unmark, wrap as one.
                Row {
                    objectName: "markedLine"
                    visible: row.modelData.marked ?? false
                    spacing: Theme.space_xs

                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: Theme.dot
                        height: Theme.dot
                        radius: Theme.dot / 2
                        color: Theme.change
                    }

                    UiText {
                        anchors.verticalCenter: parent.verticalCenter
                        text: Strings.t("review.marked_label")
                        color: Theme.change
                        font.pixelSize: Theme.text_sm
                    }

                    IconButton {
                        objectName: "unmarkLine"
                        anchors.verticalCenter: parent.verticalCenter
                        iconName: "resume"
                        label: Strings.t("review.unmark")
                        tip: Strings.t("review.unmark")
                        onClicked: row.actions.mark(row.modelData.index, false)
                    }
                }

                // Edited and its Revert wrap as one.
                Row {
                    visible: row.modelData.edited ?? false
                    spacing: Theme.space_xs

                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: Theme.dot
                        height: Theme.dot
                        radius: Theme.dot / 2
                        color: Theme.change
                    }

                    UiText {
                        anchors.verticalCenter: parent.verticalCenter
                        text: Strings.t("review.edited")
                        color: Theme.change
                        font.pixelSize: Theme.text_sm
                    }

                    IconButton {
                        objectName: "revertLine"
                        visible: !row.readOnly
                        anchors.verticalCenter: parent.verticalCenter
                        iconName: "resume"
                        label: Strings.t("review.menu.revert")
                        tip: Strings.t("review.revert_tip")
                        onClicked: row.actions.revert_line(row.modelData.index)
                    }
                }
            }

            IconButton {
                objectName: "toggleChange"
                anchors.right: parent.right
                anchors.verticalCenter: quality.verticalCenter
                implicitWidth: Theme.row_sm
                implicitHeight: Theme.row_sm
                visible: !row.readOnly && (row.cleanup || row.timingFix) && (row.declined || row.selected || hover.hovered || visualFocus)
                iconName: row.declined ? "redo" : "undo"
                label: Strings.t(row.declined ? "review.accept" : "review.decline")
                tip: Strings.t(row.declined ? "review.accept_tip"
                    : row.cleanup ? "review.decline_tip" : "review.decline_timing_tip")
                onClicked: row.cleanup
                    ? row.actions.decline(row.modelData.rule, row.modelData.text, !row.declined)
                    : row.actions.decline_timing(row.modelData.index, !row.declined)
            }
        }
    }
}
