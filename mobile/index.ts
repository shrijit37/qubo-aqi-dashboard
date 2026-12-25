import { registerRootComponent } from 'expo'

// Define the background task before the React root mounts so the OS can wake
// the app to refresh the widget and Live Activity.
import './src/lib/background'
import App from './App'

registerRootComponent(App)
