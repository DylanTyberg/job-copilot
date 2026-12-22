import type { Example } from '../types'

export interface Agreement {
  scored: number
  /** Average of (agent - you). Negative means the agent is harsher than you. */
  bias: number
  /** Average size of the gap, ignoring direction. */
  meanGap: number
  withinFifteen: number
  wants: { total: number; agentAgrees: number }
  passes: { total: number; agentAgrees: number }
  /** Share of pairs you scored differently that the agent puts in the same order. 0..1, or null with no such pairs. */
  ordering: number | null
  /** Roles you want that the free filters in a scan would have dropped before the agent saw them. */
  droppedWants: number
}

export const WANT = 70
export const PASS = 50

export function agreement(examples: Example[]): Agreement {
  const scored = examples.filter((e) => e.modelScore !== null)
  const gaps = scored.map((e) => (e.modelScore as number) - e.yourScore)
  const wants = scored.filter((e) => e.yourScore >= WANT)
  const passes = scored.filter((e) => e.yourScore < PASS)
  let same = 0
  let pairs = 0
  for (let i = 0; i < scored.length; i++) {
    for (let j = i + 1; j < scored.length; j++) {
      const you = scored[i].yourScore - scored[j].yourScore
      if (you === 0) continue
      pairs++
      const agent = (scored[i].modelScore as number) - (scored[j].modelScore as number)
      if (agent !== 0 && Math.sign(agent) === Math.sign(you)) same++
      else if (agent === 0) same += 0.5
    }
  }
  const avg = (n: number[]) => (n.length ? n.reduce((a, b) => a + b, 0) / n.length : 0)
  return {
    scored: scored.length,
    bias: avg(gaps),
    meanGap: avg(gaps.map(Math.abs)),
    withinFifteen: gaps.filter((g) => Math.abs(g) <= 15).length,
    wants: { total: wants.length, agentAgrees: wants.filter((e) => (e.modelScore as number) >= WANT).length },
    passes: { total: passes.length, agentAgrees: passes.filter((e) => (e.modelScore as number) < PASS).length },
    ordering: pairs ? same / pairs : null,
    droppedWants: wants.filter((e) => e.wouldBeSkipped.length > 0).length,
  }
}
