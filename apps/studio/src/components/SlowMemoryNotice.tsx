import { useEffect, useState } from "react";
import { SlowNotice } from "./SlowNotice";

/** Mount for the duration of a memory request, including a background refresh. */
export function SlowMemoryNotice() {
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setVisible(true), 10_000);
    return () => clearTimeout(timer);
  }, []);
  return (
    <SlowNotice
      visible={visible}
      message="The memory engine is slow to answer."
    />
  );
}
