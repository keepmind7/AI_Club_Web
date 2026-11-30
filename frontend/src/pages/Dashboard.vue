<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api'
import BackHeader from '../components/BackHeader.vue'
import BottomSheet from '../components/BottomSheet.vue'
import Chevron from '../components/Chevron.vue'
import { category, month, thisMonth, won } from '../format'
import { showToast } from '../toast'
import type { Category, Dashboard } from '../types'

const route = useRoute()
const data = ref<Dashboard | null>(null)
const error = ref('')
const loading = ref(true)
// 출석률 기간. 계약상 기간은 attendance에만 적용되므로 전체를 다시 받아도 다른 값은 그대로다.
const year = ref('')
const mon = ref('')
// shortcut: 최근 5년만 고를 수 있다. 더 오래 운영하면 장부·모임 연도에서 목록을 만든다.
const thisYear = new Date().getFullYear()
const years = Array.from({ length: 5 }, (_, i) => String(thisYear - i))

// 기간을 다시 바꾸거나 회비를 넣어 다시 받으면 이전 요청의 응답은 버린다.
let request = 0
async function load() {
  const id = ++request
  const stale = () => id !== request
  loading.value = true
  error.value = ''
  const first = !data.value
  const q = year.value ? `?year=${year.value}${mon.value ? `&month=${mon.value}` : ''}` : ''
  try {
    const d = await api<Dashboard>('/api/dashboard' + q)
    if (stale()) return
    data.value = d
    // 운영 탭의 "회비 미납" 등에서 #구역으로 왔으면 그리고 나서 그 구역으로 내려간다.
    if (first && route.hash) nextTick(() => document.querySelector(route.hash)?.scrollIntoView())
  } catch (e) {
    if (!stale()) error.value = (e as Error).message
  } finally {
    if (!stale()) loading.value = false
  }
}
watch([year, mon], load, { immediate: true })

// 회비 표: 회원 전체가 보이고, 낸 사람의 칸을 체크해 한 번에 장부에 넣는다 (거래일 오늘).
// 금액을 적으면 칸마다 그 금액, 비우면 그 달 남은 회비. 월 회비가 없으면 금액을 꼭 적는다.
// 한 칸이라도 넣을 수 없으면 서버가 아무것도 넣지 않고 그 칸을 알려 준다.
type Pick = { member_id: number; name: string; month: string; due: number | null }
const picks = ref(new Map<string, Pick>()) // 키: "회원id|YYYY-MM"
const bulkAmount = ref<number | ''>('')
const confirming = ref(false)
const payBusy = ref(false)
const payError = ref('')
const now = thisMonth()
const shortMonth = (m: string) => `${Number(m.slice(5))}월`
const pickTotal = computed(() =>
  [...picks.value.values()].reduce((sum, p) => sum + (Number(bulkAmount.value) || p.due || 0), 0),
)
const canPay = computed(() => picks.value.size > 0 && (!!data.value?.dues_grid.monthly_dues || Number(bulkAmount.value) > 0))
type Row = Dashboard['dues_grid']['rows'][number]
// 회비 표 접기·펼치기. 처음에는 펼친다. 운영 탭 바로 가기(#dues-grid)로 오면 늘 펼친다.
const gridOpen = ref(route.hash === '#dues-grid' || localStorage.getItem('dues-grid-open') !== '0')
function onGridToggle(e: Event) {
  gridOpen.value = (e.target as HTMLDetailsElement).open
  localStorage.setItem('dues-grid-open', gridOpen.value ? '1' : '0')
}
// 접었을 때 제목 옆에 보이는 미납 칸 수 (월 회비가 있어야 미납을 판단한다)
const unpaidCells = computed(() => data.value?.dues_grid.rows.reduce((n, r) => n + r.due.filter((d) => d).length, 0) ?? 0)
// 칸 종류: 낸 달(✓), 가입 전(·), 체크해서 넣을 수 있는 칸
const cellKind = (r: Row, i: number) =>
  r.paid[i] && !r.due[i] ? 'paid' : data.value!.dues_grid.months[i] < r.joined ? 'before' : 'open'
const cellLabel = (r: Row, i: number) => (r.due[i] ? (r.paid[i] ? '일부' : '미납') : '입력')

function toggle(p: Pick) {
  const key = `${p.member_id}|${p.month}`
  if (picks.value.has(key)) picks.value.delete(key)
  else picks.value.set(key, p)
}

async function pay() {
  const list = [...picks.value.values()]
  payBusy.value = true
  payError.value = ''
  try {
    const r = await api<{ count: number; total: number }>('/api/dues', 'POST', {
      items: list.map((p) => ({ member_id: p.member_id, month: p.month })),
      ...(Number(bulkAmount.value) > 0 && { amount: Number(bulkAmount.value) }),
    })
    showToast(`${r.count}칸, ${won(r.total)}을 장부에 넣었어요.`)
    picks.value.clear()
    await load() // 잔액·미납 목록·표를 함께 새로
  } catch (e) {
    payError.value = (e as Error).message
  } finally {
    payBusy.value = false
    confirming.value = false
  }
}

const categories = Object.keys(category) as Category[]
const h2 = 'text-xl font-semibold text-brand'
const table = 'w-full border-collapse text-[15px] tabular-nums'
const th = 'border-b border-line py-2.5 pr-3 text-left text-sm font-medium text-muted last:pr-0'
const td = 'border-b border-line-soft py-[11px] pr-3 last:pr-0'
// 입력 칸 글자는 16px: iPhone은 그보다 작은 칸을 누르면 화면을 확대한다
const select = 'min-h-11 min-w-[120px] rounded-[10px] border border-field bg-surface px-2.5 text-base disabled:opacity-45'
</script>

<template>
  <BackHeader to="/staff" label="운영" wide />
  <div class="flex w-full mx-auto max-w-[1080px] flex-col gap-9 px-5 pt-6 pb-14 lg:px-10 lg:pt-8">
    <div class="flex flex-wrap items-end justify-between gap-3">
      <h1 class="text-[28px] font-semibold text-brand lg:text-[30px]">운영 대시보드</h1>
      <a href="/club-admin/club/transaction/add/" class="inline-flex min-h-11 items-center rounded-[10px] bg-accent px-[18px] text-[15px] font-medium text-white">장부 입력</a>
    </div>

    <p v-if="!data && error" role="alert" class="text-warn">{{ error }}</p>
    <p v-else-if="!data" class="text-muted">불러오는 중…</p>
    <template v-else>
      <section aria-labelledby="ledger" class="flex flex-col gap-2 border-b border-line pb-7">
        <h2 id="ledger" class="text-[22px] font-semibold text-brand">장부 잔액 <span class="tabular-nums">{{ won(data.balance) }}</span></h2>
        <p class="text-[15px] leading-relaxed text-ink-2">이월 {{ won(data.carry_over) }}에 이월 기준일 다음 날부터의 거래를 더한 금액이에요.</p>
      </section>

      <section id="unpaid-dues" aria-labelledby="dues-title" class="flex scroll-mt-4 flex-col gap-2.5">
        <h2 id="dues-title" :class="h2">회비 미납 <span :class="data.unpaid_dues.length ? 'text-warn' : 'text-muted'">{{ data.unpaid_dues.length }}명</span></h2>
        <p class="text-sm text-muted">지난달까지 기준이에요.</p>
        <p v-if="!data.unpaid_dues.length" class="text-[15px] text-muted">없어요.</p>
        <ul v-else class="border-t border-line text-[15px]">
          <li v-for="u in data.unpaid_dues" :key="u.member_id" class="flex flex-wrap justify-between gap-x-3 border-b border-line-soft py-[11px]">
            <span class="font-medium">{{ u.name }}</span>
            <span class="text-ink-2">{{ u.months.map(month).join(', ') }}</span>
          </li>
        </ul>
      </section>

      <section id="dues-grid" aria-labelledby="grid-title" class="scroll-mt-4">
        <!-- 접고 펼 수 있다. 상태는 기억하고, 운영 탭의 바로 가기(#dues-grid)로 오면 늘 펼친다 -->
        <details :open="gridOpen" class="group" @toggle="onGridToggle">
        <summary class="-my-1.5 flex min-h-11 cursor-pointer list-none items-center justify-between gap-3">
          <h2 id="grid-title" :class="h2">회비 납부 현황</h2>
          <span class="flex shrink-0 items-center gap-2 text-sm text-muted">
            <b v-if="unpaidCells" class="text-warn">미납 {{ unpaidCells }}칸</b>
            {{ gridOpen ? '접기' : '펼치기' }}
            <span class="transition-transform group-open:rotate-90"><Chevron /></span>
          </span>
        </summary>
        <div class="mt-2.5 flex flex-col gap-2.5">
        <p class="text-sm text-muted">
          최근 12달 · 회원 {{ data.dues_grid.rows.length }}명.
          <template v-if="data.dues_grid.monthly_dues">월 회비 {{ won(data.dues_grid.monthly_dues) }}. ✓는 낸 달, 미납·일부는 덜 낸 달이에요.</template>
          <template v-else><b class="text-ink-2">월 회비가 정해지지 않아</b> 미납은 표시하지 않고, 장부에 넣은 회비를 ✓와 금액으로 보여요.
            관리자 화면의 운영 설정에서 월 회비를 넣으면 미납도 보여요.</template>
          낸 사람의 칸을 체크하고 [장부에 넣기]를 누르면 오늘 날짜로 한 번에 들어가요.
        </p>
        <p v-if="payError" role="alert" class="text-sm text-warn">{{ payError }}</p>
        <p v-if="!data.dues_grid.rows.length" class="text-[15px] text-muted">회원이 없어요.</p>
        <!-- 이름 칸은 표에서 떼어 왼쪽에 고정하고, 오른쪽 달 부분만 옆으로 스크롤한다 (sticky를 쓰지 않아 iPhone Safari에서도 이름이 밀리지 않는다).
             두 쪽의 줄 높이는 h-12로 맞춘다. 달 쪽 스크롤 상자만 rtl이라 휴대폰에서 처음부터 최근 달(오른쪽 끝)이 보인다. -->
        <div v-else class="flex w-fit max-w-full text-sm">
          <table aria-hidden="true" class="shrink-0 border-collapse">
            <thead><tr><th class="h-12 border-b border-line pr-3 text-left font-medium text-muted">회원</th></tr></thead>
            <tbody>
              <tr v-for="r in data.dues_grid.rows" :key="r.member_id">
                <th class="h-12 max-w-[7.5em] border-b border-line-soft pr-3 text-left font-medium">
                  <span class="block truncate">{{ r.name }}</span>
                  <span v-if="r.status !== 'active'" class="block text-[11px] leading-tight font-normal text-muted">{{ r.status_label }}</span>
                </th>
              </tr>
            </tbody>
          </table>
          <div class="min-w-0 overflow-x-auto [direction:rtl]">
            <table class="border-collapse tabular-nums [direction:ltr]">
              <caption class="sr-only">회원별 월별 회비 납부. {{ month(data.dues_grid.months[0]) }}부터 {{ month(now) }}까지</caption>
              <thead>
                <tr>
                  <th scope="col" class="sr-only">회원</th>
                  <th v-for="m in data.dues_grid.months" :key="m" scope="col"
                    class="h-12 min-w-12 border-b border-line px-1 text-center font-medium text-muted" :title="month(m)">
                    <span v-if="m.endsWith('-01') || m === data.dues_grid.months[0]" class="block text-[11px] leading-tight">{{ m.slice(0, 4) }}</span>
                    {{ shortMonth(m) }}
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="r in data.dues_grid.rows" :key="r.member_id">
                  <th scope="row" class="sr-only">{{ r.name }}</th>
                  <td v-for="(m, i) in data.dues_grid.months" :key="m" class="h-12 border-b border-line-soft p-0.5 text-center">
                    <span v-if="cellKind(r, i) === 'paid'"
                      class="inline-flex h-10 min-w-10 flex-col items-center justify-center rounded-lg bg-ok-soft px-1 font-bold leading-none text-ok"
                      :title="won(r.paid[i])" :aria-label="`${month(m)} 납부 ${won(r.paid[i])}`">
                      ✓<span v-if="!data.dues_grid.monthly_dues" class="mt-0.5 text-[10px] font-medium">{{ r.paid[i].toLocaleString('ko-KR') }}</span>
                    </span>
                    <span v-else-if="cellKind(r, i) === 'before'" class="text-field" aria-label="가입 전">·</span>
                    <label v-else
                      class="inline-flex h-10 min-w-12 cursor-pointer items-center justify-center gap-1 rounded-lg border px-1 text-xs font-bold
                        has-checked:border-accent has-checked:bg-accent-soft has-checked:text-accent-ink"
                      :class="r.due[i] && m !== now ? 'border-warn/40 bg-warn-soft text-warn' : 'border-field text-muted'">
                      <input type="checkbox" class="size-4 accent-accent" :disabled="payBusy"
                        :checked="picks.has(`${r.member_id}|${m}`)" :aria-label="`${r.name} ${month(m)} ${cellLabel(r, i)}`"
                        @change="toggle({ member_id: r.member_id, name: r.name, month: m, due: r.due[i] })" />
                      {{ cellLabel(r, i) }}
                    </label>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <!-- 체크한 칸이 있으면 화면 아래에 붙는 넣기 줄 -->
        <div v-if="picks.size" class="sticky bottom-[calc(72px+env(safe-area-inset-bottom))] z-10 flex flex-wrap items-center justify-between gap-2
          rounded-xl border border-line bg-surface px-4 py-3 shadow-lg lg:bottom-4">
          <span class="flex flex-wrap items-center gap-2 text-[15px] font-medium">
            {{ picks.size }}칸 · {{ won(pickTotal) }}
            <label class="flex items-center gap-1.5 text-sm font-normal text-muted">칸마다
              <input v-model.number="bulkAmount" type="number" min="1" inputmode="numeric"
                :placeholder="data.dues_grid.monthly_dues ? '남은 회비' : '금액 필수'"
                class="h-11 w-28 rounded-lg border border-field bg-surface px-2 text-base text-ink" />원
            </label>
          </span>
          <span class="flex gap-2">
            <button type="button" class="min-h-11 rounded-[10px] border border-field px-3.5 text-[15px]" :disabled="payBusy" @click="picks.clear()">선택 해제</button>
            <button type="button" class="min-h-11 rounded-[10px] bg-accent px-4 text-[15px] font-bold text-white disabled:opacity-45"
              :disabled="payBusy || !canPay" @click="confirming = true">장부에 넣기</button>
          </span>
        </div>
        </div>
        </details>
      </section>

      <div class="flex flex-wrap gap-x-10 gap-y-7">
        <section aria-labelledby="monthly" class="flex min-w-0 flex-[999_1_520px] flex-col gap-2.5">
          <h2 id="monthly" :class="h2">월별 정산</h2>
          <p class="text-sm text-muted">전체 기간</p>
          <p v-if="!data.monthly.length" class="text-[15px] text-muted">거래가 없어요.</p>
          <div v-else class="overflow-x-auto">
            <table :class="table">
              <thead><tr><th :class="th">월</th><th :class="th" class="text-right">들어온 돈</th><th :class="th" class="text-right">나간 돈</th><th :class="th" class="text-right">차액</th></tr></thead>
              <tbody>
                <tr v-for="m in data.monthly" :key="m.month">
                  <td :class="td">{{ month(m.month) }}</td>
                  <td :class="td" class="text-right">{{ won(m.income) }}</td>
                  <td :class="td" class="text-right">{{ won(m.expense) }}</td>
                  <td :class="[td, m.income < m.expense && 'text-warn']" class="text-right font-medium">
                    {{ m.income < m.expense ? `${won(m.expense - m.income)} 적자` : won(m.income - m.expense) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section aria-labelledby="totals" class="flex min-w-0 flex-[1_1_280px] flex-col gap-2.5">
          <h2 id="totals" :class="h2">구분별 합계</h2>
          <p class="text-sm text-muted">이월 기준일 다음 날부터</p>
          <table :class="table">
            <tbody>
              <tr v-for="c in categories" :key="c">
                <th scope="row" :class="td" class="text-left font-normal">{{ category[c] }}</th>
                <td :class="td" class="text-right">{{ won(data.totals[c]) }}</td>
              </tr>
            </tbody>
          </table>
        </section>
      </div>

      <section aria-labelledby="att-title" class="flex flex-col gap-3">
        <div class="flex flex-wrap items-end justify-between gap-3">
          <h2 id="att-title" :class="h2">출석률</h2>
          <div class="flex flex-wrap gap-2">
            <div class="flex flex-col gap-1">
              <label for="att-year" class="text-sm text-muted">연도</label>
              <select id="att-year" v-model="year" :class="select" @change="mon = ''">
                <option value="">전체 기간</option>
                <option v-for="y in years" :key="y" :value="y">{{ y }}년</option>
              </select>
            </div>
            <div class="flex flex-col gap-1">
              <label for="att-month" class="text-sm text-muted">월</label>
              <select id="att-month" v-model="mon" :disabled="!year" :class="select">
                <option value="">1년 전체</option>
                <option v-for="m in 12" :key="m" :value="String(m)">{{ m }}월</option>
              </select>
            </div>
          </div>
        </div>
        <p v-if="loading" class="text-muted">불러오는 중…</p>
        <p v-else-if="error" role="alert" class="text-warn">{{ error }}</p>
        <p v-else-if="!data.attendance.length" class="text-[15px] text-muted">활동 회원이 없어요.</p>
        <div v-else class="overflow-x-auto">
          <table :class="table">
            <thead><tr><th :class="th">회원</th><th :class="th" class="text-right">출석한 모임</th><th :class="th" class="text-right">출석률</th></tr></thead>
            <tbody>
              <tr v-for="a in data.attendance" :key="a.member_id">
                <td :class="td">{{ a.name }}</td>
                <td :class="td" class="text-right">{{ a.total }}번 중 {{ a.present }}번</td>
                <td :class="td" class="text-right font-medium">{{ a.rate === null ? '-' : `${a.rate}%` }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
  </div>
  <BottomSheet v-if="confirming" title="회비를 장부에 넣을까요?" action="장부에 넣기" tone="accent" :busy="payBusy"
    @close="confirming = false" @confirm="pay">
    체크한 {{ picks.size }}칸, 합계 {{ won(pickTotal) }}을 오늘 날짜의 회비 거래로 넣어요.
    모임통장에 실제로 들어온 돈인지 먼저 확인해 주세요. 잘못 넣었으면 관리자 화면의 장부 거래에서 지울 수 있어요.
  </BottomSheet>
</template>
