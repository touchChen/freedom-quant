import { useState } from "react";

export function useTask() {
  const [state, setState] = useState({ data: null, error: null, loading: false });
  const run = async (fn) => {
    setState({ data: null, error: null, loading: true });
    try {
      const data = await fn();
      setState({ data, error: null, loading: false });
      return data;
    } catch (error) {
      setState({ data: null, error: error.message, loading: false });
      return null;
    }
  };
  return { ...state, run };
}
