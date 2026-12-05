import {expect,it} from 'vitest'
import {matchOption} from '../src/utils/matchOption'
it('保留胜负否定方向、进球盘口及中文队名',()=>{
  const game={sport:'football',away_team:{source_name:'Real Sociedad de Fútbol',name_zh:'皇家社会'},home_team:{source_name:'Villarreal CF',name_zh:'比利亚雷亚尔'}}
  expect(matchOption('Will Real Sociedad de Fútbol win on 2026-12-05?','No',game)).toBe('皇家社会不胜')
  expect(matchOption('Villarreal CF vs. Real Sociedad de Fútbol: O/U 4.5','Under',game)).toBe('比利亚雷亚尔 对 皇家社会 · 总进球小于 4.5 球')
})

it('显示 NBA 所选球队和总分方向',()=>{
  const game={sport:'nba',home_team:{source_name:'76ers',name_zh:'76 人'},away_team:{source_name:'Hawks',name_zh:'老鹰'}}
  expect(matchOption('76ers vs. Hawks','76ers',game)).toBe('76 人 对 老鹰 · 选 76 人 获胜')
  expect(matchOption('76ers vs. Hawks: O/U 209.5','Over 209.5',game)).toBe('76 人 对 老鹰 · 总分大于 209.5 分')
  expect(matchOption('76ers vs. Hawks: O/U 209.5','Over 210.5',game)).toContain('210.5')
})
it('在未维护中文名时为截图中的球队提供一致的中文显示',()=>{
  const game={sport:'football',home_team:{source_name:'1. FC Union Berlin',name_zh:'1. FC Union Berlin'},away_team:{source_name:'Hamburger SV'}}
  expect(matchOption('Will 1. FC Union Berlin win?','No',game,false)).toBe('柏林联合不胜')
  expect(matchOption('1. FC Union Berlin vs. Hamburger SV: O/U 1.5','Over',game)).toBe('柏林联合 对 汉堡 · 总进球大于 1.5 球')
})
