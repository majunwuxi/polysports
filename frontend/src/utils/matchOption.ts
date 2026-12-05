type Team = {source_name?: string, name_zh?: string}
type Match = {sport?: string, home_team?: Team, away_team?: Team}

const chineseTeamFallbacks = new Map([
  ['afc bournemouth', '伯恩茅斯'],
  ['hull city afc', '赫尔城'],
  ['1. fc union berlin', '柏林联合'],
  ['hamburger sv', '汉堡'],
  ['cd santa clara', '圣克拉拉'],
  ['fc porto', '波尔图'],
])

export function matchTeamName(source?: string, maintained?: string) {
  return maintained && maintained !== source
    ? maintained
    : chineseTeamFallbacks.get(source?.trim().toLowerCase() ?? '') || maintained || source
}

export function matchOption(question: string, outcome: string, game: Match, includeMatchup = true) {
  let title = question?.trim() || '市场信息未知'
  let selection = outcome?.trim() || '选项信息未知'
  for (const team of [game.home_team, game.away_team]) {
    const display = matchTeamName(team?.source_name, team?.name_zh)
    if (team?.source_name && display) {
      title = title.split(team.source_name).join(display)
      if (selection === team.source_name) selection = display
    }
  }
  const direction = /^(over|under)(?:\s+(\d+(?:\.\d+)?))?$/i.exec(selection)
  const total = /\bO\/U\s+(\d+(?:\.\d+)?)$/i.exec(title)
  const yesNo = selection.toLowerCase()
  if (direction && total && (!direction[2] || Number(direction[2]) === Number(total[1]))) {
    const comparison = direction[1].toLowerCase() === 'over' ? '大于' : '小于'
    const teamName = (team?: Team) => matchTeamName(team?.source_name, team?.name_zh)
    const home = teamName(game.home_team), away = teamName(game.away_team)
    const matchup = home && away ? home + ' 对 ' + away :
      title.slice(0, total.index).replace(/[:：\s]+$/, '').replace(/\s+vs\.?\s+/gi, ' 对 ')
    const prefix = includeMatchup && matchup ? matchup + ' · ' : ''
    if (game.sport === 'football') return prefix + '总进球' + comparison + ' ' + total[1] + ' 球'
    if (game.sport === 'nba') return prefix + '总分' + comparison + ' ' + total[1] + ' 分'
  }
  const winChoice = /^Will (.+?) win(?: on \d{4}-\d{2}-\d{2})?\?$/i.exec(title)
  const drawChoice = /^Will (.+?) end in a draw(?: on \d{4}-\d{2}-\d{2})?\?$/i.exec(title)
  if (yesNo === 'yes' || yesNo === 'no') {
    if (winChoice) return winChoice[1] + (yesNo === 'yes' ? '获胜' : '不胜')
    if (drawChoice) return drawChoice[1].replace(/\s+vs\.?\s+/gi, ' 对 ') + (yesNo === 'yes' ? '打平' : '不打平')
  }
  const matchup = title.split(/\s+vs\.?\s+/i)
  if (game.sport === 'nba' && matchup.length === 2 &&
      matchup.some(team => team.trim().toLowerCase() === selection.toLowerCase())) {
    return matchup.join(' 对 ') + ' · 选 ' + selection + ' 获胜'
  }
  const win = /^Will (.+?) win(?: on (\d{4}-\d{2}-\d{2}))?\?$/i.exec(title)
  if (win) title = win[1] + '是否获胜' + (win[2] ? '（' + win[2] + '）' : '')
  else if (/^Will .+ end in a draw(?: on \d{4}-\d{2}-\d{2})?\?$/i.test(title))
    title = title.replace(/^Will (.+) end in a draw(.*?)\?$/i, '$1 是否战平$2').replace(/ on (\d{4}-\d{2}-\d{2})$/, '（$1）')
  title = title.replace(/\s+vs\.?\s+/gi, ' 对 ').replace(/\bO\/U\s+(?=\d)/gi, game.sport === 'football' ? '总进球数 ' : '总分 ').replace(/\bSpread:\s*/gi, '让分：')
  const labels: Record<string,string> = {yes:'是', no:'否', over:'大于', under:'小于', draw:'平局'}
  selection = labels[selection.toLowerCase()] ?? selection.replace(/^(Over|Under)\s+(?=\d)/i, (_, side:string) => labels[side.toLowerCase()] + ' ')
  return title + ' · ' + selection
}
