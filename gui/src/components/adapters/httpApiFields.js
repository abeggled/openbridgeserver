// Values of HTTP_API profile fields (instance_fields), in the type the profile declares.
// The server checks the type strictly: "42" is no integer.

export function isNumberField(field) {
  return field?.type === 'integer' || field?.type === 'number'
}

// The value an input's raw text (or a checkbox's checked state) stands for.
export function fieldValue(field, raw) {
  if (isNumberField(field)) return raw === '' || raw == null ? null : Number(raw)
  return raw
}

// The input type for a field that is no checkbox.
export function fieldInputType(field) {
  if (field?.secret) return 'password'
  return isNumberField(field) ? 'number' : 'text'
}
