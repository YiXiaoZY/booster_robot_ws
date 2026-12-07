# K1「踢球 / 大力踢球」Web 按钮接入方案

机器人侧已经做好并实测通过，Web/后端只需要加白名单 + 按钮分组。
机器人侧不用再改任何代码。

## 0. 机器人侧已就绪（2026-12-07 实测）

控制桥（`wondermeet_booster_control`）新增：

- 状态 `soccer`：从「行走模式」调用 `ChangeMode(kSoccer)`，会等模式真正生效再回 ack（最多 12s）；
  从足球模式回「行走模式」用 `unlock`，现在也允许从 soccer 直接回。
- 动作 `kick`（普通踢球，power=0.5）和 `power-kick`（大力踢球，power=1.0），
  只允许在足球模式下触发；动作=先喂 0.4s 合成球目标、再开 VisualKick V1、再喂 3.5s 后关闭，
  实测机器人会摆一次腿并站稳，**不需要真的看见球**；两次动作之间有 3s 冷却（motion 从 V2 切到 V1 体控要 ~1.2s，喂球窗口必须盖住这段）。

MQTT 端到端实测（本机直发 `wondermeet/robot/K1-002/control`）：

```
state   soccer   -> ack ok   mode=kSoccer  body=kBody10
action  kick     -> ack ok   mode=kSoccer  body=kBody14   (V1 视觉踢球体控已拉起)
state   unlock   -> ack ok   mode=kWalking body=kBody12
action  power-kick -> ack ok mode=kSoccer  body=kBody14
```

## 1. 后端补丁

### 1.1 `backend/app/control/capabilities.py`

在 `BOOSTER_STATES` / `BOOSTER_STATE_LABELS` / `BOOSTER_STATE_KEYS` 里加 `soccer`
（顺序就是按钮顺序，建议放最后），动作里加两个 `mode` 为 `soccer` 的条目：

```python
# 阻尼 → 准备 → 行走 → 足球（遥控器：进入足球大师 = LT+RT+B，行走中 LT+A 切足球模式）
BOOSTER_STATES = ('lock', 'stand', 'unlock', 'soccer')
BOOSTER_STATE_LABELS = {
    'lock': '阻尼模式',
    'stand': '准备模式',
    'unlock': '行走模式',
    'soccer': '足球模式',
}
BOOSTER_STATE_KEYS = {
    'stand': 'L2 + Start',
    'unlock': 'R2 + A',
    'lock': 'L2 + Back',
    'soccer': 'LT + A',
}
BOOSTER_ACTION_SPECS = (
    {'id': 'get-up', 'label': '起身（进入行走）', 'mode': 'prepare'},
    {'id': 'handshake', 'label': '握手', 'mode': 'walking'},
    {'id': 'wave', 'label': '挥手', 'mode': 'walking'},
    {'id': 'cancel', 'label': '取消动作', 'mode': 'walking'},
    # 足球模式下由桥端喂合成球目标 + VisualKick V1 实现，不需要相机看到球。
    {'id': 'kick', 'label': '踢球', 'mode': 'soccer'},
    {'id': 'power-kick', 'label': '大力踢球', 'mode': 'soccer'},
)
```

同时把原来 `# kick 曾经登记过…暂时下线` 的注释删掉。

### 1.2 `backend/app/control/models.py`

第 9 行的 `RobotState` 是手写 Literal，不加会被 pydantic 挡掉（422）：

```python
RobotState = Literal['stand', 'unlock', 'lock', 'crouch', 'soccer']
```

协议层不用动：`action_id` 正则 `^[a-z][a-z0-9_-]{0,31}$` 已覆盖 `kick`、`power-kick`；
`service.py` 的状态/动作校验都是读 capabilities，白名单加了就生效。

## 2. 前端补丁 `frontend/src/components/RobotControl.vue`

### 2.1 类型与文案（第 10、27-28、46、48 行）

```ts
type RobotState='stand'|'unlock'|'lock'|'crouch'|'soccer'
```

```ts
// 动作按“需要的模式”分组：准备 / 行走 / 足球
const prepareActions=computed(()=>actions.value.filter(item=>item.mode==='prepare'))
const walkingActions=computed(()=>actions.value.filter(item=>item.mode==='walking'))
const soccerActions=computed(()=>actions.value.filter(item=>item.mode==='soccer'))
```

注意 `walkingActions` 从 `!=='prepare'` 改成 `==='walking'`，否则足球动作会混进“行走模式下”。

```ts
const stateLabels:Record<RobotState,string>={stand:'站立',unlock:'解锁',lock:'锁定',crouch:'蹲下',soccer:'足球模式'}
const stateIcons:Record<string,Component>={stand:PersonStanding,unlock:Unlock,lock:Lock,crouch:ArrowDown,soccer:PersonStanding}
```

（`state_labels` 由后端下发，前端这两个表只是别的品牌缺省时的兜底。）

### 2.2 模板：动作卡片加第三组（第 427-441 行之后）

```html
<div v-if="soccerActions.length" class="action-group">
  <p class="action-group-title">足球模式下（先切足球模式）</p>
  <div class="action-grid">
    <button
      v-for="item in soccerActions"
      :key="item.id"
      class="action-button"
      :disabled="!session||sendingAction||!status?.enabled"
      :aria-label="`执行动作：${item.label}`"
      @click="sendAction(item.id)"
    >
      <Gamepad2 :size="18"/><span>{{item.label}}</span>
    </button>
  </div>
</div>
```

模板结构不用改：状态按钮 `v-for="state in states"` 和动作分组都从 capabilities 渲染，
后端加完就多出一个「足球模式」状态按钮和两个动作按钮。

## 3. 改完怎么测

1. `cd backend && .venv-win\\Scripts\\python.exe -m pytest -q`；`cd frontend && npm run build`。
2. 重启后端（前端走 `npm run dev` 或重新构建后刷新）。
3. 打开机器人控制台 → 接管 → 依次点：准备模式 → 行走模式 → 足球模式（会等 1~3 秒切换）。
4. 点「踢球」或「大力踢球」：机器人应在 1 秒内摆腿一次并站稳，页面提示执行成功。
5. 点「行走模式」回到行走；点「阻尼模式」会先挡住（行走中直接阻尼会摔倒），先回准备再阻尼。

## 4. 已知边界

- 足球模式下平台 WASD 不能走：桥端 `move()` 只放行 `kWalking`，足球模式里点方向键会返回
  `state_not_allowed: move requires kWalking`。要让足球模式也能走，需要把桥里 `move()` 的
  模式判断放开到 `{2, 4}`，并现场确认 kSoccer 下 MoveCommand 的速度安全（现有限幅 vx 0.30 / vy 0.20 / vyaw 0.50）。
- 冷却 3s：连点会被拒，提示 `action_cooldown`。
- 如果机器人上缺足球 agent 的库（`libbrain__rosidl_generator_py.so`），动作会返回
  `kick_unavailable: kick feeder unavailable: ...`；桥已经通过 `LD_LIBRARY_PATH` 指向
  `/opt/booster/booster_agent_data/data/agents/extract/com.boosterobotics.soccer/agent/brain/lib`。
- 动作不会替机器人切模式：要切足球模式得先按状态按钮，这是控制台既有设计。

# 头部俯仰控制（head）接入方案

机器人侧同样已经做好并实测通过（2026-12-07），Web/后端只需要加一个 `head` 指令 + 一个滑条。

## 5. 机器人侧已就绪

- 新增首类指令 `action=head`，参数 `pitch`（弧度，绝对角度）：负=抬头、正=低头，
  范围 `[-0.2967, 0.7505]`（来自 `robot_config.yaml` 的 `Head_pitch` 限位）。
  超出范围会被桥端夹紧（不报错），非数字才返回 `bad_pitch`。
- 只动俯仰：yaw 保持当前值（从 `/joint_states` 的 `AAHead_Yaw` 读）。
- 实现：桥读 `/joint_states` 当前头姿 → 按距离折算时长（约 0.5 rad/s，夹 400–3000ms）
  → `RotateHeadWithTime(pitch, yaw, duration_ms)`，模式真正到位才回 ack。
- 要求非阻尼模式（准备/行走/足球都行）；不需要接管以外的会话前提，但和别的指令一样要在接管会话里发。
- 端到端实测（本机直发 MQTT，同时看 `/joint_states`）：

```
action head pitch=0.65  -> ack ok  Head_Pitch 0.442 -> 0.653   (低头)
action head pitch=-0.25 -> ack ok  Head_Pitch 0.653 -> -0.250  (抬头)
action head pitch=0.0   -> ack ok  Head_Pitch -0.250 -> -0.001 (回正)
```

## 6. 后端补丁

### 6.1 `backend/app/control/models.py`

```python
class CommandRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=64)
    action: Literal['move', 'stop', 'state', 'action', 'head']
    direction: Direction | None = None
    state: RobotState | None = None
    action_id: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_-]{0,31}$')
    pitch: float | None = None
    speed: Literal['default'] = 'default'
```

`require_payload()` 里补：

```python
if self.action == 'head':
    if self.pitch is None:
        raise ValueError('头部指令需要 pitch')
    if not -0.2967 <= self.pitch <= 0.7505:
        raise ValueError('头部角度超出范围')
elif self.pitch is not None:
    raise ValueError('只有头部指令可以带 pitch')
```

### 6.2 `backend/app/control/service.py`

`command()` 里加（非 booster 品牌直接 409）：

```python
if data.action == 'head' and robot['brand'] != 'booster':
    raise ControlError(409, '该设备不支持头部控制')
```

并把调用改成带 pitch：

```python
return self._publish(
    robot, session.id, session.sequence, data.action,
    data.direction, data.state, data.action_id, data.pitch,
)
```

`_publish()` 签名加 `pitch: float | None = None`，TTL 表加一项、命令体加字段：

```python
ttl = {'move': 0.8, 'state': 30.0, 'stop': 5.0, 'action': 10.0, 'head': 5.0}[action]
...
elif action == 'head':
    command['pitch'] = pitch
```

## 7. 前端补丁 `frontend/src/components/RobotControl.vue`

`sendCommand` 的动作类型加 `'head'`，payload 加 `pitch?:number`：

```ts
async function sendCommand(
  action:'move'|'stop'|'state'|'action'|'head',
  payload:{direction?:Direction;state?:RobotState;action_id?:string;pitch?:number}={},
){ ... }
```

加状态与函数（放在 `sendAction` 旁边）：

```ts
const headPitch=ref(0)                 // 弧度；负=抬头，正=低头
const sendingHead=ref(false)
const headMin=-0.2967, headMax=0.7505
let headTimer:ReturnType<typeof setTimeout>|undefined

async function sendHead(pitch:number){
  if(!session.value||!status.value?.enabled)return
  sendingHead.value=true;error.value=''
  try{
    await sendCommand('head',{pitch:Math.max(headMin,Math.min(headMax,pitch))})
    headPitch.value=pitch
    hint.value=`头部角度：${Math.round(pitch*180/Math.PI)}°（负=抬头）`
  }catch(e){failCommand(e)}
  finally{sendingHead.value=false}
}

// 拖动滑条时节流 150ms，松手时也发一次
function onHeadInput(event:Event){
  const value=Number((event.target as HTMLInputElement).value)
  headPitch.value=value
  clearTimeout(headTimer)
  headTimer=setTimeout(()=>{void sendHead(value)},150)
}
```

模板（放在动作卡片旁边，`status?.enabled` 与接管会话都满足才可点）：

```html
<div class="head-control">
  <p class="action-group-title">头部俯仰（负=抬头，正=低头）</p>
  <div class="head-buttons">
    <button :disabled="sendingHead||!session||!status?.enabled"
            @click="sendHead(-0.25)">抬头</button>
    <button :disabled="sendingHead||!session||!status?.enabled"
            @click="sendHead(0)">回正</button>
    <button :disabled="sendingHead||!session||!status?.enabled"
            @click="sendHead(0.65)">低头</button>
  </div>
  <input type="range" :min="headMin" :max="headMax" step="0.01"
         :value="headPitch" :disabled="sendingHead||!session||!status?.enabled"
         @input="onHeadInput">
  <span>{{Math.round(headPitch*180/Math.PI)}}°</span>
</div>
```

## 8. 验收

1. `cd backend && .venv-win\Scripts\python.exe -m pytest -q`；`cd frontend && npm run build`。
2. 接管 → 准备 → 行走（阻尼态下会被拒：`head control needs a powered mode`）。
3. 点「低头」约 1 秒后头转向地面，点「抬头」指向天花板，点「回正」回到水平；
   拖动滑条连续发指令时机器人平滑跟随。
4. 若点完没反应：看 Ack 的 `code`——`bad_pitch` 是参数问题，`state_not_allowed` 是机器人还在阻尼态。

