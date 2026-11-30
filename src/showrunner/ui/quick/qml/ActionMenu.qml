import QtQuick
import QtQuick.Controls.Basic
import Showrunner

// A right-click menu over a list of actions given by Python, each {key, text, enabled}, an optional tip and an optional
// `group` that starts a new group with a line above it. It only draws and says which action was picked; what the
// actions are and what they do is decided where the list comes from.
Menu {
    id: menu

    property var actions: []

    signal picked(string key)

    padding: Theme.space_sm

    background: Rectangle {
        implicitWidth: Theme.menu_width
        radius: Theme.radius_md
        color: Theme.panel_2
        border.width: Theme.stroke
        border.color: Theme.line_strong
    }

    Instantiator {
        model: menu.actions

        delegate: MenuRow {
            required property var modelData

            text: modelData.text
            tip: modelData.tip || ""
            available: modelData.enabled
            groupStart: modelData.group ?? false
            // Closed before the action runs: an action that changes the list removes this row, and the menu would
            // stay open without the row that closes it.
            onTriggered: {
                const key = modelData.key
                menu.close()
                if (available)
                    menu.picked(key)
            }
        }

        onObjectAdded: (index, object) => menu.insertItem(index, object)
        onObjectRemoved: (index, object) => menu.removeItem(object)
    }
}
