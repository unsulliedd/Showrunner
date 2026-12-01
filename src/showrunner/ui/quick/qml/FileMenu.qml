import QtQuick
import Showrunner

// A file's right-click menu: Open, in the program the system opens its type with, and Show in folder, and where the
// row shows subtitle work (`review`) Open in Review. Declared inside the row it belongs to, which it fills; only the
// right button is taken, so the row's own clicks still reach it.
Item {
    id: fileMenu

    property string path
    property bool review: false

    anchors.fill: parent

    TapHandler {
        acceptedButtons: Qt.RightButton
        onTapped: point => menu.popup(fileMenu, point.position.x, point.position.y)
    }

    ActionMenu {
        id: menu

        objectName: "fileMenu"
        actions: [
            {"key": "open", "text": Strings.t("file.open"), "tip": Strings.t("file.open_tip"), "enabled": true},
            {"key": "show", "text": Strings.t("file.show"), "tip": Strings.t("file.show_tip"), "enabled": true}
        ].concat(fileMenu.review ? [{"key": "review", "text": Strings.t("review.open"), "enabled": true, "group": true}] : [])
        onPicked: key => {
            const path = fileMenu.path
            // Later, so that the row is not freed while its own menu is still closing.
            Qt.callLater(() => key === "open" ? app.open_file(path)
                               : key === "show" ? app.show_file(path) : app.review.open(path, -1))
        }
    }
}
