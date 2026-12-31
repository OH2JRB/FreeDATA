import { ref, computed, getCurrentInstance, onMounted, onUnmounted } from "vue";

export function useIsMobile(breakpoint = 720) {
  const windowWidth = ref(window.innerWidth);

  const updateWidth = () => {
    windowWidth.value = window.innerWidth;
  };

  if (getCurrentInstance()) {
    onMounted(() => window.addEventListener("resize", updateWidth));
    onUnmounted(() => window.removeEventListener("resize", updateWidth));
  } else {
    // used by a plain module (messagesHandler): listens as long as the page does
    window.addEventListener("resize", updateWidth);
  }

  const isMobile = computed(() => windowWidth.value < breakpoint);
  return { isMobile, windowWidth };
}
