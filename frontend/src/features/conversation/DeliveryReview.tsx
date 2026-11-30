import { useState } from 'react';
import { Alert, Button, Checkbox, Form, Input, InputNumber, Modal, Radio, Select } from 'antd';
import { engineeringAPI } from '../engineering/api';

type Review = {
  decision: 'accepted' | 'revise';
  reason?: string;
  manual_minutes?: number;
  assisted_minutes?: number;
  manual_revisions?: number;
  checked?: boolean;
  reason_group?: string;
};
type Reply = { available: boolean; review: Review | null };

export function DeliveryReview({ taskId, artifactId }: { taskId: string; artifactId?: string }) {
  const [open, setOpen] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const [form] = Form.useForm<Review>();
  const path = '/tasks/' + encodeURIComponent(taskId) + '/review';
  async function edit() {
    setBusy(true);
    setError('');
    try {
      const reply = await engineeringAPI<Reply>(
        path + (artifactId ? '?artifact_id=' + encodeURIComponent(artifactId) : ''),
      );
      if (!reply.available) throw new Error('任务成功交付后可评价。');
      setOpen(true);
      form.resetFields();
      if (reply.review) form.setFieldsValue(reply.review);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function save(value: Review) {
    setBusy(true);
    setError('');
    try {
      await engineeringAPI(path, { ...value, artifact_id: artifactId });
      setOpen(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div>
      <Button type="link" size="small" onClick={edit} loading={!open && busy}>
        {artifactId ? '评价此版报告' : '评价回答'}
      </Button>
      {!open && error && <Alert type="warning" title={error} />}
      <Modal
        title="交付反馈"
        open={open}
        forceRender
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        okText="保存反馈"
        confirmLoading={busy}
      >
        <Form form={form} layout="vertical" onFinish={save}>
          <Form.Item
            name="decision"
            label="这份结果能否直接使用？"
            rules={[{ required: true, message: '请选择使用情况' }]}
          >
            <Radio.Group
              options={[
                { label: '可直接使用', value: 'accepted' },
                { label: '需要修正', value: 'revise' },
              ]}
            />
          </Form.Item>
          <Form.Item name="reason" label="原因或需要修正的内容">
            <Input.TextArea maxLength={400} rows={2} />
          </Form.Item>
          <Form.Item name="reason_group" label="问题分类（可选）">
            <Select
              allowClear
              options={['口径', '数值', '来源', '报告表达', '其他'].map((value) => ({ value }))}
            />
          </Form.Item>
          <Form.Item name="checked" valuePropName="checked">
            <Checkbox>已用独立数据核对结论</Checkbox>
          </Form.Item>
          <Form.Item name="manual_minutes" label="同等任务手工完成的实测分钟数（可选）">
            <InputNumber min={0.01} max={10080} />
          </Form.Item>
          <Form.Item name="assisted_minutes" label="使用工作台完成的实测分钟数（可选）">
            <InputNumber min={0.01} max={10080} />
          </Form.Item>
          <Form.Item name="manual_revisions" label="本次交付经过的人工修订次数（可选）">
            <InputNumber min={0} max={1000} precision={0} />
          </Form.Item>
        </Form>
        {error && <Alert type="error" title={error} />}
      </Modal>
    </div>
  );
}
