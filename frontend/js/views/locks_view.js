export const locksView = `
<section class="view" v-if="tab===6">
  <header class="view-head"><h2>争用锁</h2><p class="muted">发证互斥占位 · 产量顶替互斥</p></header>
  <div class="panel">
    <p class="hint">
      产量写口占位键「产量顶替互斥」：同小区并发产量记载只许一路成算，落败会话仅留产量争用痕（审计 action=争用失败），
      锁随事务收口即释放；缓存日值在任何一路都禁顶替正式产量。
    </p>
  </div>
  <div class="toolbar" v-if="canDispatch">
    <input v-model="lockKey" placeholder="锁键 cert:season:variety" />
    <button class="btn accent" @click="acquireLock">获取</button>
    <button class="btn" @click="releaseLock">释放</button>
  </div>
  <table class="data-table">
    <thead><tr><th>键</th><th>持有人</th><th>获取时刻</th><th>TTL</th></tr></thead>
    <tbody>
      <tr v-for="l in locks" :key="l.lock_key">
        <td>{{ l.lock_key }}</td><td>{{ l.holder }}</td><td>{{ l.acquired_at }}</td><td class="num">{{ l.ttl_seconds }}</td>
      </tr>
    </tbody>
  </table>
</section>`;
