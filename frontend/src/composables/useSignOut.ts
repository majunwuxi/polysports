import type { Ref } from 'vue'
import { useRouter } from 'vue-router'
import { ApiError, clearSession, logout } from '../auth'

export function useSignOut(message: Ref<string>) {
  const router = useRouter()
  return async function signOut() {
    try {
      await logout()
      await router.replace('/login')
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        clearSession()
        await router.replace('/login')
      } else {
        message.value = '退出请求未确认，请重试。'
      }
    }
  }
}
