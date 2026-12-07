import QtQuick
import QtQuick.Controls.Basic
import Showrunner

// One row of a themed menu; a checkable row shows a check mark when chosen. The first row of a group after the first
// draws a line above itself, so a menu's rows read in groups.
MenuItem {
    id: row

    // What the row does, said on hover; empty for a row whose text says it all.
    property string tip
    // False draws the row greyed out while it stays hoverable, so its tip can say why it cannot be picked; a disabled
    // item gets no hover at all. The menu decides what picking it does.
    property bool available: true
    property bool groupStart: false

    // The line and the space around it belong to the row, so the menu needs no item of another kind between its rows.
    topInset: groupStart ? 2 * Theme.space_sm + Theme.stroke : 0
    topPadding: topInset
    bottomPadding: 0
    implicitHeight: Theme.row_md + topInset
    // Its text's own width: the menu keeps its width and widens only for a row that would not fit it.
    implicitWidth: implicitContentWidth + leftPadding + rightPadding

    // Beside the menu rather than under the row, which would cover the rows below. Also shown for the highlighted row,
    // so the keys reach it too.
    Tip {
        x: row.width + Theme.space_sm
        y: 0
        visible: (row.hovered || row.highlighted) && row.tip !== ""
        text: row.tip
    }

    Rectangle {
        visible: row.groupStart
        y: Theme.space_sm
        width: row.width
        height: Theme.stroke
        color: Theme.line
    }

    indicator: Icon {
        x: Theme.space_md
        y: row.topInset + (row.height - row.topInset - height) / 2
        visible: row.checked
        name: "check"
        size: Theme.icon_sm
        color: Theme.control
    }

    contentItem: UiText {
        leftPadding: row.checkable ? Theme.icon_sm + Theme.space_md : 0
        text: row.text
        verticalAlignment: Text.AlignVCenter
        color: row.enabled && row.available ? Theme.ink : Theme.faint
    }

    background: Rectangle {
        radius: Theme.radius_sm
        color: row.highlighted && row.enabled && row.available ? Theme.select : "transparent"
    }
}
