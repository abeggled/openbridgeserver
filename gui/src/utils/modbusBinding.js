// Modbus text registers (#1548): one read of holding or input registers covers at most
// 125 registers, so a text block is limited to that.
export const MODBUS_STRING_MAX_REGISTERS = 125

/** True when the Modbus binding config reads a text register block. */
export function isModbusStringFormat(cfg) {
  return cfg?.data_format === 'string'
}
