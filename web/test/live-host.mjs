// Stand-in for the main site's keyed account boundary. Only the transport is
// synthetic. Render the same Conversation component and styles as both sites.
import { createApp, h, ref } from 'vue'
import Conversation from '../src/Conversation.vue'
import '../src/style.css'

const current = ref('tenant-a')
window.changeTenant = account => { current.value = account }
const host = account => ({
  account,
  laboratory: window.laboratory,
  draftOwner: window.allowDrafts ? () => current.value === account ? account + '-offline' : undefined : undefined,
  transport: (path, options) => {
    if (account !== current.value) throw new Error('Account changed')
    return window.mockRequest(account, path, options)
  },
})

createApp({ render: () => h(Conversation, { key: current.value, host: host(current.value) }) }).mount('#app')
