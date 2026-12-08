import QtQuick
import QtQuick.Controls.Basic
import Showrunner

// A right-click menu over a list of actions given by Python, each {key, text, enabled}, an optional tip and an optional
// `group` that starts a new group with a line above it. It only draws and says which action was picked; what the
// actions are and what they do is decided where the list comes from.
Menu {
    id: actionMenu

    property var actions: []
    // The widest row's own width: a row whose text would not fit the menu's width widens the menu.
    property real widest: 0

    signal picked(string key)

    padding: Theme.space_sm

    background: Rectangle {
        implicitWidth: Math.max(Theme.menu_width, actionMenu.widest + actionMenu.leftPadding + actionMenu.rightPadding)
        radius: Theme.radius_md
        color: Theme.panel_2
        border.width: Theme.stroke
        border.color: Theme.line_strong
    }

    // A count, not the actions: Python gives a new list on every change of the place, and a new list would make every
    // row again while the menu is open, so a row under the pointer would be gone when the click lands. The rows take
    // the new texts and states in place.
    Instantiator {
        model: actionMenu.actions.length

        delegate: MenuRow {
            required property int index
            // A list that shrinks reaches a row that is gone before the row is.
            readonly property var modelData: actionMenu.actions[index] ?? ({ key: "", text: "", enabled: false })

            text: modelData.text
            tip: modelData.tip || ""
            available: modelData.enabled
            groupStart: modelData.group ?? false
            // A text set or changed after the row was made widens the menu too.
            onImplicitWidthChanged: actionMenu.widest = Math.max(actionMenu.widest, implicitWidth)
            // Closed before the action runs: an action that changes the list removes this row, and the menu would
            // stay open without the row that closes it.
            onTriggered: {
                const key = modelData.key
                actionMenu.close()
                if (available)
                    actionMenu.picked(key)
            }
        }

        onObjectAdded: (index, object) => {
            actionMenu.widest = Math.max(actionMenu.widest, object.implicitWidth)
            actionMenu.insertItem(index, object)
        }
        onObjectRemoved: (index, object) => actionMenu.removeItem(object)
    }
}
