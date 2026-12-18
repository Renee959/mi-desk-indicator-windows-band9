"""Windows Bluetooth pairing state and system confirmation."""
import asyncio

async def inspect_pairing(address, *, request=False):
    from winrt.windows.devices.bluetooth import BluetoothDevice, BluetoothLEDevice

    number = int(address.replace(':', ''), 16)
    result = {}
    for label, device_type in (('ble', BluetoothLEDevice), ('spp', BluetoothDevice)):
        device = None
        try:
            device = await asyncio.wait_for(device_type.from_bluetooth_address_async(number), 7)
            if device is None:
                result[label] = {'known': False}
                continue
            pairing = device.device_information.pairing
            details = {'known': True, 'paired': pairing.is_paired,
                       'can_pair': pairing.can_pair, 'connected': device.connection_status.name == 'CONNECTED'}
            result[label] = details
            if request and label == 'ble' and not details['paired'] and details['can_pair']:
                paired = await asyncio.wait_for(pairing.pair_async(), 40)
                details['result'] = paired.status.name
                details['paired'] = paired.status.name in ('PAIRED', 'ALREADY_PAIRED')
        except (OSError, RuntimeError, TimeoutError) as error:
            result.setdefault(label, {})['error'] = str(error) or type(error).__name__
        finally:
            if device is not None:
                device.close()
    return result
