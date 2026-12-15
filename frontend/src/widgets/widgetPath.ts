/**
 * Widget-Pfad für den Kamera-Proxy (#1504).
 *
 * Mehrere Kamera-Widgets einer Seite können dieselbe URL mit verschiedenen
 * Zugangsdaten nutzen. Der Proxy liest die Zugangsdaten aus der gespeicherten
 * Seite und braucht deshalb die Widget-ID, bei einem Mini-Widget zuerst die des
 * Grundrisses.
 */

/** Widget-Typen, die selbst eine Kamera sind oder Kamera-Mini-Widgets enthalten. */
const WIDGET_PATH_TYPES: readonly string[] = ['Kamera', 'Grundriss']

/** Props für ein Widget der Seite: nur Kamera und Grundriss bekommen ihren Pfad. */
export function widgetPathProps(type: string, id: string): { widgetPath?: string[] } {
  return WIDGET_PATH_TYPES.includes(type) ? { widgetPath: [id] } : {}
}

/** Props für ein Mini-Widget im Grundriss mit dem Pfad *parent*. */
export function miniWidgetPathProps(parent: string[] | undefined, type: string, id: string): { widgetPath?: string[] } {
  return parent && type === 'Kamera' ? { widgetPath: [...parent, id] } : {}
}
