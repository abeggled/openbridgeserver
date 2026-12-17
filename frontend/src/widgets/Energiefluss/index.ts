import { WidgetRegistry } from '@/widgets/registry'
import Widget from './Widget.vue'
import Config from './Config.vue'

interface EntityConfig {
  id: string
  secondary_dp_id?: string
}

WidgetRegistry.register({
  type: 'Energiefluss',
  label: 'widgets.energiefluss.title',
  icon: '⚡',
  group: 'Anzeige',
  minW: 4, minH: 4,
  defaultW: 6, defaultH: 5,
  component: Widget,
  configComponent: Config,
  defaultConfig: { label: '', entities: [] },
  compatibleTypes: ['FLOAT', 'INTEGER'],
  noDatapoint: true,
  getExtraDatapointIds: (config) => {
    const entities = config.entities as EntityConfig[] | undefined
    // Das optionale Zweitobjekt (#1565) wird wie das Leistungsobjekt abonniert.
    const ids = (entities ?? []).flatMap((e) => [e.id, e.secondary_dp_id]).filter((id): id is string => !!id)
    const houseDp = config.house_dp as string | undefined
    if (houseDp) ids.push(houseDp)
    return ids
  },
})
