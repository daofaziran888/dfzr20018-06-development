<template>
  <section class="page" data-module="irrigation">
    <header class="page-head">
      <div>
        <h2>灌溉排涝</h2>
        <p class="page-desc">
          地块台账的灌溉安排入口：按地块日额度核销水表实读，确定今天还能安排多少水；只有核清够量才向现场发可执行的用水安排。
        </p>
      </div>
      <div class="page-actions">
        <RouterLink class="btn" to="/plot">返回地块台账</RouterLink>
        <button class="btn" data-testid="refresh" type="button" @click="reloadAll">刷新</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" role="alert" data-testid="error">{{ errorMessage }}</p>

    <section class="stat-row">
      <article v-for="card in summaryCards" :key="card.label" class="stat-card">
        <span class="stat-label">{{ card.label }}</span>
        <strong class="stat-value">{{ card.value }}</strong>
      </article>
    </section>

    <!-- 地块额度查询 -->
    <section class="water-panel" data-testid="quota-panel">
      <h3>地块当日额度核销</h3>
      <form class="filter-bar" @submit.prevent="loadQuota">
        <label class="filter-item">
          <span>地块</span>
          <select v-model="quotaQuery.plot" data-testid="quota-plot">
            <option v-for="plot in plots" :key="plot.code" :value="plot.code">{{ plot.label }}</option>
          </select>
        </label>
        <label class="filter-item">
          <span>日期</span>
          <input v-model="quotaQuery.date" data-testid="quota-date" type="date" />
        </label>
        <button class="btn" data-testid="quota-query" type="submit">查剩余水量</button>
      </form>
      <div v-if="quota" class="quota-grid" data-testid="quota-result">
        <div><span class="stat-label">生效日额度</span><strong>{{ quota['日额度'] }} 方</strong></div>
        <div><span class="stat-label">已核实际用水</span><strong>{{ quota['已核实际用水'] }} 方</strong></div>
        <div><span class="stat-label">剩余额度</span><strong data-testid="quota-remaining">{{ quota['剩余额度'] }} 方</strong></div>
        <div><span class="stat-label">待回传单</span><strong>{{ quota['待回传核销单'].length }}</strong></div>
      </div>
      <p v-if="quota && !quota['生效额度']" class="error-text">
        该地块当日还没有生效额度，请先登记日额度。
      </p>
    </section>

    <!-- 核销单办理 -->
    <section class="water-panel" data-testid="reconcile-panel">
      <h3>灌溉用水核销单</h3>
      <form class="water-form" @submit.prevent="submitReconcile">
        <label v-for="field in reconcileFields" :key="field.key" class="filter-item">
          <span>{{ field.label }}</span>
          <input
            v-model="reconcileValues[field.key]"
            :data-testid="`reconcile-${field.key}`"
            :placeholder="field.placeholder"
            :type="field.type ?? 'text'"
          />
        </label>
        <button class="btn primary" data-testid="reconcile-submit" type="submit">签发核销单</button>
      </form>
      <p class="hint">
        跨午夜分段核销时填写首日/次日地块与午夜读数，两段会分别按各自日期和地块核销，
        不共用额度；已核销后再补报读数只按增量扣水。
      </p>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>核销单号</th><th>地块</th><th>日期</th><th>批准额度</th>
              <th>原读数</th><th>水表读数</th><th>实际用水</th><th>剩余额度</th><th>状态</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="slip in slips" :key="String(slip.id)" :data-testid="`slip-${slip.id}`">
              <td>{{ slip['核销单号'] }}</td>
              <td>{{ slip['关联地块'] }}</td>
              <td>{{ slip['核销日期'] }}</td>
              <td>{{ slip['批准额度'] }}</td>
              <td>{{ slip['原读数'] || '—' }}</td>
              <td>{{ slip['水表读数'] || '—' }}</td>
              <td>{{ slip['实际用水'] }}</td>
              <td>{{ slip['剩余额度'] }}</td>
              <td>{{ slip['核销状态'] }}</td>
              <td class="row-actions">
                <button
                  class="link"
                  type="button"
                  :data-testid="`report-${slip.id}`"
                  @click="reportReading(slip)"
                >
                  {{ slip['核销状态'] === '待回传' ? '回传实读' : '补报实读' }}
                </button>
              </td>
            </tr>
            <tr v-if="!slips.length">
              <td colspan="10" class="empty-state">暂无核销单，先登记日额度后签发核销单。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 日额度登记 -->
    <section class="water-panel" data-testid="quota-register-panel">
      <h3>地块日额度登记 / 更正</h3>
      <form class="water-form" @submit.prevent="submitQuota">
        <label class="filter-item">
          <span>地块</span>
          <select v-model="quotaValues.plot" data-testid="register-quota-plot">
            <option v-for="plot in plots" :key="plot.code" :value="plot.code">{{ plot.label }}</option>
          </select>
        </label>
        <label class="filter-item">
          <span>日期</span>
          <input v-model="quotaValues.date" data-testid="register-quota-date" type="date" />
        </label>
        <label class="filter-item">
          <span>日额度（方）</span>
          <input v-model="quotaValues.amount" data-testid="register-quota-amount" placeholder="例如 70" />
        </label>
        <label class="filter-item">
          <span>备注</span>
          <input v-model="quotaValues.note" data-testid="register-quota-note" placeholder="额度更正原因" />
        </label>
        <button class="btn primary" data-testid="register-quota-submit" type="submit">登记额度</button>
      </form>
      <p class="hint">额度更正会生成新版本；已发出的核销单保留签发时的批准额度和实际用水，不会被回写。</p>
    </section>

    <!-- 用水申请 -->
    <section class="water-panel" data-testid="request-panel">
      <h3>灌溉用水申请（地块排程）</h3>
      <form class="water-form" @submit.prevent="submitRequest">
        <label class="filter-item">
          <span>地块</span>
          <select v-model="requestValues.plot" data-testid="request-plot">
            <option v-for="plot in plots" :key="plot.code" :value="plot.code">{{ plot.label }}</option>
          </select>
        </label>
        <label class="filter-item">
          <span>申请日期</span>
          <input v-model="requestValues.date" data-testid="request-date" type="date" />
        </label>
        <label class="filter-item">
          <span>申请时段</span>
          <input v-model="requestValues.slot" data-testid="request-slot" placeholder="清晨-最后可用时段" />
        </label>
        <label class="filter-item">
          <span>申请水量（方）</span>
          <input v-model="requestValues.amount" data-testid="request-amount" placeholder="例如 45" />
        </label>
        <button class="btn primary" data-testid="request-submit" type="submit">提交申请</button>
      </form>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>申请单号</th><th>地块</th><th>日期</th><th>时段</th><th>申请水量</th>
              <th>已占时段</th><th>排程结果</th><th>关联安排单</th><th>说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in requests" :key="String(item.id)" :data-testid="`request-${item.id}`">
              <td>{{ item['申请单号'] }}</td>
              <td>{{ item['关联地块'] }}</td>
              <td>{{ item['申请日期'] }}</td>
              <td>{{ item['申请时段'] }}</td>
              <td>{{ item['申请水量'] }}</td>
              <td>{{ item['已占时段'] }}</td>
              <td :data-testid="`request-result-${item.id}`">{{ item['排程结果'] }}</td>
              <td>{{ item['关联安排单'] || '—' }}</td>
              <td>{{ item['排程说明'] }}</td>
            </tr>
            <tr v-if="!requests.length">
              <td colspan="9" class="empty-state">暂无用水申请。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 用水安排 -->
    <section class="water-panel" data-testid="arrangement-panel">
      <h3>用水安排</h3>
      <form class="water-form" @submit.prevent="submitArrangement">
        <label class="filter-item">
          <span>地块</span>
          <select v-model="arrangementValues.plot" data-testid="arrangement-plot">
            <option v-for="plot in plots" :key="plot.code" :value="plot.code">{{ plot.label }}</option>
          </select>
        </label>
        <label class="filter-item">
          <span>安排日期</span>
          <input v-model="arrangementValues.date" data-testid="arrangement-date" type="date" />
        </label>
        <label class="filter-item">
          <span>安排水量（方）</span>
          <input v-model="arrangementValues.amount" data-testid="arrangement-amount" placeholder="例如 45" />
        </label>
        <label class="filter-item">
          <span>核销单号</span>
          <input v-model="arrangementValues.slip" data-testid="arrangement-slip" placeholder="例如 WC-PLOT-002-2026-12-04-001" />
        </label>
        <button class="btn primary" data-testid="arrangement-submit" type="submit">办理用水安排</button>
      </form>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>安排单号</th><th>地块</th><th>日期</th><th>安排水量</th><th>执行状态</th>
              <th>关联核销单</th><th>批准额度快照</th><th>剩余额度</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in arrangements" :key="String(item.id)" :data-testid="`arrangement-${item.id}`">
              <td>{{ item['安排单号'] }}</td>
              <td>{{ item['关联地块'] }}</td>
              <td>{{ item['安排日期'] }}</td>
              <td>{{ item['安排水量'] }}</td>
              <td :data-testid="`arrangement-state-${item.id}`">{{ item['执行状态'] }}</td>
              <td>{{ item['关联核销单'] || '—' }}</td>
              <td>{{ item['批准额度快照'] }}</td>
              <td>{{ item['剩余额度'] }}</td>
              <td class="row-actions">
                <button
                  class="link"
                  type="button"
                  :data-testid="`arrangement-start-${item.id}`"
                  @click="startArrangement(item)"
                >
                  开始执行
                </button>
              </td>
            </tr>
            <tr v-if="!arrangements.length">
              <td colspan="9" class="empty-state">暂无用水安排。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import { fetchJson, postJson } from '@/api/client'
import { createEntry, listEntries, runAction } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const route = useRoute()

const RECONCILE_KEY = 'irrigation_reconcile'
const QUOTA_KEY = 'irrigation_quota'
const REQUEST_KEY = 'irrigation_request'
const ARRANGEMENT_KEY = 'irrigation_arrangement'

type PlotOption = { code: string; label: string }
type QuotaView = {
  关联地块: string
  额度日期: string
  生效额度: Record<string, unknown> | null
  日额度: number
  已核实际用水: number
  已批准额度: number
  剩余额度: number
  待回传核销单: string[]
}

const today = '2026-12-04'

const plots = ref<PlotOption[]>([])
const slips = ref<EntryRow[]>([])
const requests = ref<EntryRow[]>([])
const arrangements = ref<EntryRow[]>([])
const errorMessage = ref('')
const quota = ref<QuotaView | null>(null)

const quotaQuery = ref({ plot: 'PLOT-001', date: today })
const reconcileValues = ref<Record<string, string>>({
  plot: '', date: today, approved: '', start: '', end: '', midnight: '',
  nextPlot: '', nextDate: '', session: '', note: '',
})
const quotaValues = ref({ plot: 'PLOT-001', date: today, amount: '', note: '' })
const requestValues = ref({ plot: 'PLOT-001', date: today, slot: '清晨-最后可用时段', amount: '' })
const arrangementValues = ref({ plot: 'PLOT-001', date: today, amount: '', slip: '' })

const reconcileFields = [
  { key: 'plot', label: '地块', placeholder: 'PLOT-001' },
  { key: 'date', label: '核销日期', placeholder: '', type: 'date' },
  { key: 'approved', label: '批准额度（可选）', placeholder: '留空取当日额度' },
  { key: 'start', label: '水表原读数', placeholder: '例如 0' },
  { key: 'end', label: '水表读数', placeholder: '留空表示待回传' },
  { key: 'midnight', label: '跨午夜分界读数（可选）', placeholder: '填午夜读数即拆两段' },
  { key: 'nextPlot', label: '次日地块（可选）', placeholder: '跨午夜后实际地块' },
  { key: 'nextDate', label: '次日日期（可选）', placeholder: '', type: 'date' },
  { key: 'session', label: '泵送批次（可选）', placeholder: '同一次泵送共用' },
  { key: 'note', label: '备注', placeholder: '来源/更正说明' },
]

const summaryCards = computed(() => [
  { label: '核销单总数', value: slips.value.length },
  { label: '待回传实读', value: slips.value.filter((row) => row['核销状态'] === '待回传').length },
  { label: '可执行安排', value: arrangements.value.filter((row) => row['执行状态'] === '可执行').length },
  { label: '待授权申请', value: requests.value.filter((row) => row['排程结果'] === '已占最后时段未授权用水').length },
])

function setPlotDefaults(list: PlotOption[]) {
  const first = list[0]?.code ?? 'PLOT-001'
  const requested = String(route.query.plot || '')
  const selected = list.some((item) => item.code === requested) ? requested : first
  quotaQuery.value.plot = selected
  quotaValues.value.plot = selected
  requestValues.value.plot = selected
  arrangementValues.value.plot = selected
  reconcileValues.value.plot = selected
}

async function loadPlots() {
  // 先完成地块台账里已有的地块登记，灌溉入口再按这批地块读取。
  const payload = await listEntries('plot')
  plots.value = payload.items.map((row) => ({
    code: String(row['登记编号'] || row['地块编号'] || ''),
    label: `${row['地块编号'] || row['登记编号']}（${row['土壤类型'] ?? '—'}）`,
  })).filter((item) => item.code)
  setPlotDefaults(plots.value)
}

async function loadSlips() {
  slips.value = (await listEntries(RECONCILE_KEY)).items
}

async function loadRequests() {
  requests.value = (await listEntries(REQUEST_KEY)).items
}

async function loadArrangements() {
  arrangements.value = (await listEntries(ARRANGEMENT_KEY)).items
}

async function loadQuota() {
  if (!quotaQuery.value.plot || !quotaQuery.value.date) return
  const params = new URLSearchParams({
    plot: quotaQuery.value.plot,
    date: quotaQuery.value.date,
  })
  quota.value = await fetchJson<QuotaView>(`/api/irrigation/quota?${params}`)
}

async function reloadAll() {
  errorMessage.value = ''
  try {
    await Promise.all([loadPlots(), loadSlips(), loadRequests(), loadArrangements()])
    await loadQuota()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '灌溉数据读取失败'
  }
}

async function submitQuota() {
  errorMessage.value = ''
  try {
    const values = {
      关联地块: quotaValues.value.plot,
      额度日期: quotaValues.value.date,
      日额度: quotaValues.value.amount,
      备注说明: quotaValues.value.note,
    }
    const result = await createEntry(QUOTA_KEY, values)
    if (!result.ok) throw new Error(result.message)
    quotaQuery.value = { plot: quotaValues.value.plot, date: quotaValues.value.date }
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记额度失败'
  }
}

async function submitReconcile() {
  errorMessage.value = ''
  try {
    const v = reconcileValues.value
    const values: Record<string, string> = {
      关联地块: v.plot,
      核销日期: v.date,
      批准额度: v.approved,
      原读数: v.start,
      水表读数: v.end,
      泵送批次: v.session,
      备注说明: v.note,
    }
    if (v.midnight || v.nextPlot || v.nextDate) {
      values.午夜读数 = v.midnight
      values.首日地块 = v.plot
      values.首日日期 = v.date
      values.次日地块 = v.nextPlot || v.plot
      values.次日日期 = v.nextDate || v.date
    }
    if (!v.end) values.待回传 = '是'
    // 跨午夜拆分时，结束读数取分界后的读数。
    if (v.midnight) {
      values.水表结束读数 = v.end
      delete values.水表读数
    }
    const result = await createEntry(RECONCILE_KEY, values)
    if (!result.ok) throw new Error(result.message)
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '签发核销单失败'
  }
}

async function reportReading(slip: EntryRow) {
  const raw = window.prompt(
    slip['核销状态'] === '待回传' ? '输入回传的水表读数' : '输入补报后的水表读数',
    String(slip['水表读数'] || ''),
  )
  if (raw === null || raw.trim() === '') return
  errorMessage.value = ''
  try {
    const result = await runAction(RECONCILE_KEY, Number(slip.id), '回传实读', { 水表读数: raw.trim() })
    if (!result.ok) throw new Error(result.message)
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '实读回传失败'
  }
}

async function submitRequest() {
  errorMessage.value = ''
  try {
    const result = await createEntry(REQUEST_KEY, {
      关联地块: requestValues.value.plot,
      申请日期: requestValues.value.date,
      申请时段: requestValues.value.slot,
      申请水量: requestValues.value.amount,
    })
    if (!result.ok) throw new Error(result.message)
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '提交用水申请失败'
  }
}

async function submitArrangement() {
  errorMessage.value = ''
  try {
    const result = await createEntry(ARRANGEMENT_KEY, {
      关联地块: arrangementValues.value.plot,
      安排日期: arrangementValues.value.date,
      安排水量: arrangementValues.value.amount,
      关联核销单: arrangementValues.value.slip,
    })
    if (!result.ok) throw new Error(result.message)
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '办理用水安排失败'
  }
}

async function startArrangement(item: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await runAction(ARRANGEMENT_KEY, Number(item.id), '开始执行')
    if (!result.ok) throw new Error(result.message)
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '开始执行失败'
  }
}

onMounted(reloadAll)
</script>
