import { render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'
import type { Event as TEvent, EventType, MetaFieldDefinition, Variable } from '@/types'
import { EventForm } from '@/pages/events/EventForm'

// Minimal fixtures: the event type has no field definitions so the form renders
// only the Details card (no FieldValueControl / MetaFieldControl branches).
export const EVENT_TYPE = {
  id: 'et-1',
  name: 'checkout',
  display_name: 'Checkout',
  field_definitions: [],
} as unknown as EventType

export const EXISTING_EVENT = {
  id: 'ev-1',
  event_type_id: 'et-1',
  name: 'checkout:completed',
  description: '',
  status: 'draft',
  sunset_at: null,
  metric_breakdown_columns: [],
  tags: [],
  field_values: [],
  meta_values: [],
} as unknown as TEvent

export const TEMPLATE_EVENT_TYPE = {
  ...EVENT_TYPE,
  field_definitions: [
    {
      id: 'field-variant',
      event_type_id: 'et-1',
      name: 'variant',
      display_name: 'Variant',
      field_type: 'string',
      is_required: false,
      enum_options: null,
      order: 0,
    },
  ],
} as unknown as EventType

export const JSON_TEMPLATE_EVENT_TYPE = {
  ...TEMPLATE_EVENT_TYPE,
  field_definitions: [
    ...TEMPLATE_EVENT_TYPE.field_definitions,
    {
      id: 'field-payload',
      event_type_id: 'et-1',
      name: 'payload',
      display_name: 'Payload',
      field_type: 'json',
      is_required: false,
      enum_options: null,
      order: 1,
    },
  ],
} as unknown as EventType

export const EDIT_EVENT_TYPE = {
  ...EVENT_TYPE,
  name: 'purchase',
  display_name: 'Purchase',
  field_definitions: [
    {
      id: 'field-product-id',
      event_type_id: 'et-1',
      name: 'product_id',
      display_name: 'Product ID',
      field_type: 'string',
      is_required: false,
      enum_options: null,
      order: 0,
    },
  ],
} as unknown as EventType

export const EDIT_EVENT = {
  ...EXISTING_EVENT,
  name: 'Trial Started',
  field_values: [{ field_definition_id: 'field-product-id', value: '${product_id}' }],
} as unknown as TEvent

export const PRODUCT_ID_VARIABLE: Variable = {
  id: 'var-product-id',
  project_id: 'project-1',
  name: 'product_id',
  source_name: 'product_id',
  variable_type: 'string',
  description: 'Store product / SKU identifier.',
  allowed_values: [],
  bindings: [],
}

export const KEYS_FIELD: MetaFieldDefinition = {
  id: 'mf-keys',
  project_id: 'project-1',
  name: 'jira_keys',
  display_name: 'Jira keys',
  field_type: 'string',
  is_required: false,
  allow_multiple: true,
  enum_options: null,
  default_value: null,
  link_template: 'https://jira.example/browse/${value}',
  order: 0,
  sensitivity: 'none',
}

export function createEventFormWrapper(queryClient: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    // The form links out — to the existing event holding a claimed scan identity,
    // and to event-type creation on an empty project — so it needs a router.
    return createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(MemoryRouter, null, children),
    )
  }
}

export function renderEventForm(
  queryClient: QueryClient,
  event: TEvent | null,
  {
    eventTypes = [EVENT_TYPE],
    metaFields = [] as MetaFieldDefinition[],
    projectVariables = [] as Variable[],
  }: {
    eventTypes?: EventType[]
    metaFields?: MetaFieldDefinition[]
    projectVariables?: Variable[]
  } = {},
) {
  return render(
    createElement(EventForm, {
      slug: 'demo',
      eventTypes,
      metaFields,
      projectVariables,
      event,
      onClose: () => {},
    }),
    { wrapper: createEventFormWrapper(queryClient) },
  )
}
