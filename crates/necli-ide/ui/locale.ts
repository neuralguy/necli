import { createContext, useContext } from 'react'

export type Translate = (ru: string, en: string) => string
const russian: Translate = (ru) => ru
const english: Translate = (_, en) => en
export const translator = (language?: string) => language === 'ru' ? russian : english
export const Translation = createContext(english)
export const useTr = () => useContext(Translation)
