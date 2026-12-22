/** 领域读结果：ok / empty / failed 三态，调用方不得把 failed 当成无结果。 */
export type ReadResult<T> =
  | { status: 'ok'; data: T }
  | { status: 'empty' }
  | { status: 'failed'; reason: string; retryable: boolean };

export interface OrderQuery {
  tenantId: string;
  orderId: string;
  traceId: string;
}

export interface OrderView {
  orderId: string;
  status: string;
  amountMinor: number;
  currency: string;
  updatedAt: string;
}

export interface ShipmentView {
  orderId: string;
  carrier: string;
  trackingNo: string;
  status: string;
  updatedAt: string;
}

export interface KnowledgeQuery {
  tenantId: string;
  query: string;
  topK: number;
  traceId: string;
}

export interface KnowledgeHit {
  docId: string;
  version: string;
  title: string;
  snippet: string;
  score: number;
}

export interface AfterSaleRequest {
  tenantId: string;
  orderId: string;
  actionType: string;
  amountMinor: number;
  currency: string;
  /** 业务幂等键，由动作执行器按冻结快照生成。 */
  idempotencyKey: string;
}

/** 写结果只有三种：拿到明确回执、被业务拒绝、结果未知（待对账）。 */
export type ActionResult =
  | { status: 'confirmed'; receiptId: string }
  | { status: 'rejected'; reason: string }
  | { status: 'unknown'; reason: string };

export interface OrderPort {
  getOrder(query: OrderQuery): Promise<ReadResult<OrderView>>;
}

export interface LogisticsPort {
  getShipment(query: OrderQuery): Promise<ReadResult<ShipmentView>>;
}

export interface KnowledgePort {
  search(query: KnowledgeQuery): Promise<ReadResult<readonly KnowledgeHit[]>>;
}

/** 仅动作执行器持有；Agent 与 API 进程不注入此端口。 */
export interface ActionPort {
  submitAfterSale(request: AfterSaleRequest): Promise<ActionResult>;
  queryAfterSale(tenantId: string, idempotencyKey: string): Promise<ActionResult>;
}
