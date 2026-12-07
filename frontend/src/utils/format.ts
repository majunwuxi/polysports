const dateTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hour12: false,
})
const dateTimeSeconds = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
})

export const formatDateTime = (value: string | number | Date) => {
  if (value === '' || value == null) return '未知'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '未知' : dateTime.format(date)
}
export const formatDateTimeSeconds = (value: string | number | Date) => {
  if (value === '' || value == null) return '未知'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '未知' : dateTimeSeconds.format(date)
}
