import { describe, expect, it } from 'vitest'
import { miniWidgetPathProps, widgetPathProps } from './widgetPath'

describe('widgetPath (#1504)', () => {
  it('gives cameras and floor plans their widget id', () => {
    expect(widgetPathProps('Kamera', 'cam-1')).toEqual({ widgetPath: ['cam-1'] })
    expect(widgetPathProps('Grundriss', 'plan')).toEqual({ widgetPath: ['plan'] })
    expect(widgetPathProps('Chart', 'chart-1')).toEqual({})
  })

  it('extends the floor plan path for camera mini widgets only', () => {
    expect(miniWidgetPathProps(['plan'], 'Kamera', 'mini-1')).toEqual({ widgetPath: ['plan', 'mini-1'] })
    expect(miniWidgetPathProps(['plan'], 'Licht', 'mini-1')).toEqual({})
    expect(miniWidgetPathProps(undefined, 'Kamera', 'mini-1')).toEqual({})
  })
})
